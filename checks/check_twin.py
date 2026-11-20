"""检查真机（DEVICE=r1）整条链路：rt/lowstate 订阅 → 孪生回显 → 生成计划 → rt/arm_sdk 发布 → 安全检查。
不需要真机：本脚本自己扮演"假机器人"，在本机回环网卡 lo0、DDS 域 1 上收发（真机在域 0、机器人网卡上，互不相通）。

  假机器人：以 200 Hz 发布 rt/lowstate（关节角 / IMU / motorstate），订阅 rt/arm_sdk 记下收到的每一条；
            权重 ≥ 50 时让上半身关节"跟上"收到的指令（模拟真机运控），也可以故意断线 / 报电机故障 / 卡住不动
  被测对象：robot_view.twin.{R1StateSource, TwinRobot, ArmSdkPublisher}、ActionManager（真机配置）

  1) 订阅：收到 rt/lowstate、频率正常、关节角和假机器人发的一致
  2) 回显：孪生画面里头的位姿 = 按假机器人关节角算出来的；IMU 的偏航被去掉
  3) 发送：确认后假机器人收到的每一条 LowCmd_ = 计划文件 = 发送记录（逐字段、按顺序），最后一条权重 0
  4) 安全：没有状态时不能生成；状态断线 / 电机报错 / 跟踪误差过大 → 中止，并照样平滑释放到权重 0
用法: .venv/bin/python -m checks.check_twin（在仓库根目录）
"""
import json
import math
import sys
import tempfile
import threading
import time
from pathlib import Path

import mujoco
import numpy as np
from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelPublisher, ChannelSubscriber
from unitree_sdk2py.idl.default import unitree_hg_msg_dds__LowState_
from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_, LowState_

from robot_view.motion.joints import ARM_SDK_SLOTS, HEAD_PITCH, HEAD_YAW
from robot_view.execution.manager import ActionError, ActionManager
from robot_view.motion.collision import SelfCollisionChecker
from robot_view.model import load_r1
from robot_view.pose import lowest_point_z, stand_pose_by_slot
from robot_view.scene_export import body_poses
from robot_view.twin import config as twin_c
from robot_view.twin.robot import TwinRobot
from robot_view.twin.sender import ArmSdkPublisher
from robot_view.twin.state import R1StateSource

IFACE, DOMAIN = "lo0", 1      # 回环 + 非 0 域：和真机完全隔开
failed = 0


def check(desc: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  {'✅' if ok else '❌'} {desc}" + (f"  —— {detail}" if detail else ""))


def lowcmd_to_dict(m) -> dict:
    return {"mode_pr": m.mode_pr, "mode_machine": m.mode_machine, "reserve": list(m.reserve), "crc": m.crc,
            "motor_cmd": [{"mode": x.mode, "q": x.q, "dq": x.dq, "tau": x.tau, "kp": x.kp, "kd": x.kd,
                           "reserve": x.reserve} for x in m.motor_cmd]}


class FakeR1:
    """假机器人：发 rt/lowstate，收 rt/arm_sdk。"""

    def __init__(self):
        self.q = stand_pose_by_slot()
        self.quat = [1.0, 0.0, 0.0, 0.0]
        self.motorstate = np.zeros(35, dtype=int)
        self.publishing = True     # False = 模拟断线
        self.follow = True         # False = 模拟卡住（不跟指令）
        self.received: list[dict] = []
        self._lock = threading.Lock()
        self._pub = ChannelPublisher("rt/lowstate", LowState_)
        self._pub.Init()
        self._sub = ChannelSubscriber("rt/arm_sdk", LowCmd_)
        self._sub.Init(self._on_cmd, 50)
        self._run = True
        threading.Thread(target=self._loop, daemon=True).start()

    def _on_cmd(self, m) -> None:
        d = lowcmd_to_dict(m)
        with self._lock:
            self.received.append(d)
            if self.follow and d["mode_pr"] >= 50:
                for s in ARM_SDK_SLOTS:
                    self.q[s] = d["motor_cmd"][s]["q"]

    def _loop(self) -> None:
        msg = unitree_hg_msg_dds__LowState_()
        while self._run:
            if self.publishing:
                with self._lock:
                    for i in range(35):
                        msg.motor_state[i].q = float(self.q[i])
                        msg.motor_state[i].motorstate = int(self.motorstate[i])
                    msg.imu_state.quaternion = list(self.quat)
                self._pub.Write(msg)
            time.sleep(0.005)

    def take(self) -> list[dict]:
        with self._lock:
            out, self.received = self.received, []
            return out


def wait_status(mgr: ActionManager, pid: int, timeout: float = 15.0) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        s = mgr._get(pid)
        if s["status"] not in ("pending", "sending"):
            return s
        time.sleep(0.05)
    return mgr._get(pid)


ChannelFactoryInitialize(DOMAIN, IFACE)
r1 = load_r1()
names = {s: r1.slots[s].actuator for s in ARM_SDK_SLOTS}
robot = FakeR1()
robot.q[HEAD_PITCH], robot.q[HEAD_YAW] = math.radians(10), math.radians(-25)

# ------------------------------------------------------------------ 1
print(f"[1] 订阅 rt/lowstate（{IFACE}，DDS 域 {DOMAIN}）")
state = R1StateSource(IFACE, domain_id=DOMAIN)
state.start()
time.sleep(1.5)
s = state.latest()
check("收到了，状态新鲜", s is not None and state.fresh(), f"{state.hz():.0f} Hz，距上一条 {state.age() * 1000:.0f} ms")
check("35 个关节角和假机器人发的一致（float32 精度）", s is not None and np.allclose(s.q, robot.q, atol=1e-6))

# ------------------------------------------------------------------ 2
print("\n[2] 孪生回显")
sender = ArmSdkPublisher(IFACE, domain_id=DOMAIN)
sender.start()
twin = TwinRobot(r1, state, sender)
f = twin.get_frame()
d = mujoco.MjData(r1.model)
r1.write_joint_angles(d, s.q)
mujoco.mj_forward(r1.model, d)
d.qpos[2] -= lowest_point_z(r1.model, d)
mujoco.mj_forward(r1.model, d)
ref = body_poses(d)
check("画面标记为已连接，带 rt/lowstate 频率", f["connected"] and f["lowstate_hz"] > 50, f"{f['lowstate_hz']} Hz")
check("各零件位姿 = 按真机关节角算出来的（头俯仰 +10°、偏航 −25°）", np.allclose(f["xpos"], ref["xpos"], atol=1e-5))
robot.quat = [math.cos(0.4), 0.0, 0.0, math.sin(0.4)]          # IMU 只有偏航 46°
time.sleep(0.1)
pelvis = mujoco.mj_name2id(r1.model, mujoco.mjtObj.mjOBJ_BODY, "pelvis")
qp = twin.get_frame()["xquat"][4 * pelvis: 4 * pelvis + 4]
check("IMU 的偏航被去掉（骨盆朝向不转）", np.allclose(qp, [1, 0, 0, 0], atol=1e-5), f"骨盆四元数 {np.round(qp, 4).tolist()}")
robot.quat = [1.0, 0.0, 0.0, 0.0]

# ------------------------------------------------------------------ 3
print("\n[3] 发送到 rt/arm_sdk（真机配置的 ActionManager，100 Hz 实时）")
tmpdir = Path(tempfile.mkdtemp(prefix="r1_twin_"))
mgr = ActionManager(deliver=sender.send, get_joint_angles=twin.joint_angles, joint_names=names,
                    target="假机器人", pose_source="真机实测（rt/lowstate）", plan_dir=tmpdir, review=True,
                    check_safe=twin.check_safe, real_robot=True, collision=SelfCollisionChecker(r1))
time.sleep(0.2)
p = mgr.create_plan("look", {"yaw_deg": -20, "pitch_deg": -15, "move_s": 0.5, "hold_s": 0.3})
plan = json.loads(Path(p["file"]).read_text(encoding="utf-8"))
check("计划起始姿势 = 真机实测（头 +10° / −25°）",
      abs(math.degrees(plan["start_q"]["29"]) - 10) < 1e-3 and abs(math.degrees(plan["start_q"]["30"]) + 25) < 1e-3)
robot.take()
mgr.approve(p["id"])
st = wait_status(mgr, p["id"])
time.sleep(0.3)
got = robot.take()
log = [json.loads(line)["msg"] for line in Path(st["sent_file"]).read_text(encoding="utf-8").splitlines()]
check("发送完成", st["status"] == "done" and st["sent"] == p["n_frames"], f"{st['sent']}/{p['n_frames']} 帧")
check("假机器人收到的每一条 = 计划文件里的 msg（逐字段、按顺序）", got == [fr["msg"] for fr in plan["frames"]],
      f"收到 {len(got)} 条")
check("= 发送记录 .sent.jsonl", got == log)
check("最后一条权重 0；mode 字段和计划一致", got and got[-1]["mode_pr"] == 0
      and all(g["motor_cmd"][s]["mode"] == fr["msg"]["motor_cmd"][s]["mode"] for g, fr in zip(got, plan["frames"]) for s in range(35)))
rows = [json.loads(line) for line in Path(st["sent_file"]).read_text(encoding="utf-8").splitlines()]
mq = [r["measured_q"] for r in rows]
hold = [r for r in rows if r["phase"] == "hold"]
check("发送记录每行带实测关节角（来自 rt/lowstate），hold 时实测头偏航 ≈ −20°（假机器人立刻跟随指令）",
      all(m is not None and len(m) == len(ARM_SDK_SLOTS) for m in mq) and abs(math.degrees(hold[-1]["measured_q"]["30"]) + 20) < 0.5,
      f"hold 末尾实测偏航 {math.degrees(hold[-1]['measured_q']['30']):+.2f}°")
tr = st["tracking"]
check("跟踪误差只列头部两个关节，停稳后 < 0.5°", set(tr) == {"head_pitch", "head_yaw"}
      and all(abs(t["end_err_deg"]) < 0.5 for t in tr.values()), str(tr))

# ------------------------------------------------------------------ 4
print("\n[4] 安全检查")


def run_and_break(desc: str, breaker, restore, expect: str) -> None:
    time.sleep(1.5)                                   # 等假机器人状态稳定、上一次的权重归零
    pl = mgr.create_plan("look", {"yaw_deg": 25, "pitch_deg": 10, "move_s": 1.0, "hold_s": 3.0})
    robot.take()
    mgr.approve(pl["id"])
    time.sleep(0.6)
    breaker()
    stx = wait_status(mgr, pl["id"])
    time.sleep(0.3)
    rx = robot.take()
    restore()
    rel = [e for e in (json.loads(x) for x in Path(stx["sent_file"]).read_text(encoding="utf-8").splitlines())
           if e["source"] == "abort_release"]
    check(f"{desc} → 中止，原因写明", stx["status"] == "aborted" and expect in (stx["error"] or ""), stx["error"] or "")
    check(f"{desc} → 照样平滑释放 {len(rel)} 帧，最后一条权重 0", len(rel) == 100 and rel[-1]["msg"]["mode_pr"] == 0
          and (not rx or rx[-1]["mode_pr"] == 0 or not robot.publishing),
          f"假机器人最后收到的权重 {rx[-1]['mode_pr'] if rx else '—'}")


def stop_pub():
    robot.publishing = False


def start_pub():
    robot.publishing = True


def fault():
    robot.motorstate[HEAD_YAW] = 7


def clear_fault():
    robot.motorstate[:] = 0


def freeze():
    robot.follow = False
    robot.q[HEAD_YAW] += math.radians(40)            # 卡在离指令很远的位置


def unfreeze():
    robot.follow = True


run_and_break("rt/lowstate 中断", stop_pub, start_pub, "rt/lowstate")
run_and_break("头偏航电机 motorstate=7", fault, clear_fault, "电机报错")
run_and_break(f"关节卡住（差 > {twin_c.TRACK_ERR_DEG:.0f}° 超过 {twin_c.TRACK_ERR_S} s）", freeze, unfreeze, "跟踪误差")

time.sleep(1.5)
robot.publishing = False
time.sleep(0.4)
try:
    mgr.create_plan("look", {"yaw_deg": 10, "pitch_deg": 0})
    check("没有新鲜的 rt/lowstate 时不能生成计划", False)
except ActionError as e:
    check("没有新鲜的 rt/lowstate 时不能生成计划", "rt/lowstate" in str(e), str(e))
robot.publishing = True
time.sleep(0.5)
pk = mgr.create_plan("look", {"yaw_deg": 10, "pitch_deg": 0})
robot.publishing = False
time.sleep(0.4)
try:
    mgr.approve(pk["id"])
    check("状态断了时拒绝发送，计划仍可稍后再发", False)
except ActionError as e:
    check("状态断了时拒绝发送，计划仍可稍后再发", mgr._get(pk["id"])["status"] == "pending", str(e))

robot._run = False
print()
if failed:
    print(f"❌ {failed} 条断言没过")
    sys.exit(1)
print("✅ 全部通过")
