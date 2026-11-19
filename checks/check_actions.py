"""检查动作下发整条链路：tool → 规划 → 存盘 → 审核开关 → 发送 → 仿真执行。离线，不开网页，不连机器人，七步：
  0) Tool 层：注册表、给 LLM 的函数声明、参数校验（缺必填 / 未知参数 / 不是数字 / 超范围截断或拒绝）
  1) 规划 look：帧数、只有头在动、速度不超限、软限位截断和参数校验
  1b) 通用轨迹层（多段）：段与段首尾相接、没提到的关节保持不动、每个关节按自己的限速延长、软限位截断、非法段报错
  2) 报文格式：每帧是完整的 unitree_hg LowCmd_（5 个字段、35 个 MotorCmd_ × 7 个字段，照原项目的填法），
     数值是 float32 精确值；用 unitree_sdk2py 的 LowCmd_ 序列化再反序列化（不联网），和存的完全一样；
     符合官方"接管 / 释放"要求：第一帧 q = 实测 + 增益 + 权重 1 在同一条消息里；权重只能逐级下降、release 1 s 线性到 0
  3) 存盘、审核与发送：审核开时生成后一帧都不发；确认后发出的消息 = 计划文件 = 发送记录；拒绝 / 审核关；
     文件被改过、机器人姿势变了时拒绝发送；中止时改发 1 s 平滑释放，最后一条权重 0；孪生模式（deliver=None）只存不发
  4) 在仿真里执行：头跟上目标、release 后回正，身体不晃、手臂和腿不受影响
  5) 接收端超时：报文中断后，权重自己降到 0
用法: .venv/bin/python -m checks.check_actions（在仓库根目录）
全部通过时最后一行是"✅ 全部通过"，退出码 0；否则对应那条打 ❌，退出码 1。
"""
import json
import math
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from robot_view.execution.manager import ActionError, ActionManager
from robot_view.motion import config as c
from robot_view.motion.arm_sdk import NUM_MOTOR_CMD
from robot_view.motion.joints import ARM_SDK_SLOTS, BY_NAME, BY_SLOT, HEAD_PITCH, HEAD_SPEED, HEAD_YAW, JOINTS
from robot_view.motion.planner import Segment, plan_motion
from robot_view.tools import TOOLS, plan_tool, tool_declarations, tool_ui
from robot_view.model import load_r1
from robot_view.sim import config as sim_c
from robot_view.sim.simulator import Simulator

failed = 0


def check(desc: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  {'✅' if ok else '❌'} {desc}" + (f"  —— {detail}" if detail else ""))


def tilt_deg(qpos) -> float:
    x, y = qpos[4], qpos[5]
    return math.degrees(math.acos(max(-1.0, min(1.0, 1 - 2 * (x * x + y * y)))))


def q_of(f: dict, slot: int) -> float:
    return f["msg"]["motor_cmd"][slot]["q"]


def read_jsonl(path: str) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


def plan_look(start_q, names, yaw_deg, pitch_deg, move_s=None, hold_s=None) -> dict:
    """look 计划：走和网页 / LLM 一样的 tool 入口（不给的时长用默认值）。"""
    params = {"yaw_deg": yaw_deg, "pitch_deg": pitch_deg, "move_s": move_s, "hold_s": hold_s}
    return plan_tool("look", {k: v for k, v in params.items() if v is not None}, start_q, names)


def look(mgr: ActionManager, yaw_deg, pitch_deg, move_s=None, hold_s=None) -> dict:
    params = {"yaw_deg": yaw_deg, "pitch_deg": pitch_deg, "move_s": move_s, "hold_s": hold_s}
    return mgr.create_plan("look", {k: v for k, v in params.items() if v is not None})


def expect_error(desc: str, exc, fn) -> None:
    try:
        fn()
        check(desc, False, "没有报错")
    except exc as e:
        check(desc, True, str(e))


r1 = load_r1()
sim = Simulator(r1)
names = {s: r1.slots[s].actuator for s in ARM_SDK_SLOTS}
q0 = sim.joint_angles()
start = {s: float(q0[s]) for s in ARM_SDK_SLOTS}
others = [s for s in ARM_SDK_SLOTS if s not in (HEAD_PITCH, HEAD_YAW)]

# ------------------------------------------------------------------ 0
print("[0] Tool 层")
decl = {d["name"]: d for d in tool_declarations()}
check("注册表里有 look；声明和表单描述一一对应", "look" in TOOLS and set(decl) == set(TOOLS) == {u["name"] for u in tool_ui()})
ld = decl["look"]
props = ld["parameters"]["properties"]
check("look 的函数声明：4 个 number 参数，yaw/pitch 必填，范围 = 头部关节软限位",
      set(props) == {"yaw_deg", "pitch_deg", "move_s", "hold_s"} and ld["parameters"]["required"] == ["yaw_deg", "pitch_deg"]
      and all(v["type"] == "number" for v in props.values())
      and (props["yaw_deg"]["minimum"], props["yaw_deg"]["maximum"]) == BY_NAME["head_yaw"].limit_deg
      and (props["pitch_deg"]["minimum"], props["pitch_deg"]["maximum"]) == BY_NAME["head_pitch"].limit_deg,
      f"yaw {props['yaw_deg']['minimum']}～{props['yaw_deg']['maximum']}，pitch {props['pitch_deg']['minimum']}～{props['pitch_deg']['maximum']}")
check("函数声明只用 JSON Schema 通用字段（Gemini / OpenAI 都能直接用）",
      set(ld) == {"name", "description", "parameters"}
      and all(set(v) <= {"type", "description", "minimum", "maximum"} for v in props.values()))
lk = TOOLS["look"]
expect_error("缺必填参数时拒绝", ValueError, lambda: lk.validate({"yaw_deg": 10}))
expect_error("有未知参数时拒绝", ValueError, lambda: lk.validate({"yaw_deg": 10, "pitch_deg": 0, "roll_deg": 5}))
expect_error("参数不是数字时拒绝", ValueError, lambda: lk.validate({"yaw_deg": "abc", "pitch_deg": 0}))
expect_error("时长超范围（reject）时拒绝", ValueError, lambda: lk.validate({"yaw_deg": 10, "pitch_deg": 0, "move_s": 0.05}))
v, w = lk.validate({"yaw_deg": "120", "pitch_deg": -50})
check("角度超范围（clamp）时截到范围并给出警告；字符串数字能识别；没给的时长用默认值",
      v == {"yaw_deg": 86.0, "pitch_deg": -31.5, "move_s": 1.5, "hold_s": 2.0} and len(w) == 2, "; ".join(w))
real = {j.slot: j for j in JOINTS}
check("关节表：13 个槽位 = 官方 arm_sdk 关节，名字 = 模型执行器名，软限位在模型硬限位以内（误差 0.05°，四舍五入）",
      tuple(sorted(real)) == tuple(sorted(ARM_SDK_SLOTS)) and len(JOINTS) == 13
      and all(r1.slots[j.slot].actuator == j.name for j in JOINTS)
      and all(math.degrees(r1.slots[j.slot].joint_range[0]) - 0.05 <= j.limit_deg[0] < j.limit_deg[1]
              <= math.degrees(r1.slots[j.slot].joint_range[1]) + 0.05 for j in JOINTS))

# ------------------------------------------------------------------ 1
print("\n[1] 规划 look(yaw=+30°, pitch=−20°, move 1.5 s, hold 2 s)")
p = plan_look(start, names, 30, -20, 1.5, 2.0)
fr = p["frames"]
expect_n = 1 + round(1.5 * c.FRAME_HZ) + round(2.0 * c.FRAME_HZ) + round(c.RELEASE_S * c.FRAME_HZ)
check("帧数 = 1 enable + move + hold + release", p["n_frames"] == len(fr) == expect_n, f"{len(fr)} 帧")
move_end = [f for f in fr if f["phase"] == "move"][-1]
check("move 最后一帧到达目标（俯仰 −20°、偏航 +30°）",
      abs(math.degrees(q_of(move_end, 29)) + 20) < 1e-3 and abs(math.degrees(q_of(move_end, 30)) - 30) < 1e-3)
check("其余 11 个上半身关节每一帧都等于起始姿势",
      all(abs(q_of(f, s) - start[s]) < 1e-6 for f in fr for s in others))
speed = max(abs(math.degrees(q_of(b, k) - q_of(a, k))) * c.FRAME_HZ for a, b in zip(fr, fr[1:]) for k in (29, 30))
check(f"头的逐帧速度不超过 {HEAD_SPEED:.0f}°/s", speed <= HEAD_SPEED + 1e-3, f"最大 {speed:.1f}°/s")
p2 = plan_look(start, names, 120, 50, 0.3, 0)
check("超出软限位被截断并给出警告",
      p2["effective"]["yaw_deg"] == BY_NAME["head_yaw"].limit_deg[1] and p2["effective"]["pitch_deg"] == BY_NAME["head_pitch"].limit_deg[1]
      and sum("超出范围" in w for w in p2["warnings"]) == 2, "; ".join(p2["warnings"][:2]))
check("转得太快时 move_s 被自动延长并给出警告",
      p2["effective"]["move_s"] > 0.3 and any("延长" in w for w in p2["warnings"]), f"move_s → {p2['effective']['move_s']} s")
check("计划里记录了动作段：1 段，目标 = 生效的 yaw / pitch，帧范围覆盖 move + hold",
      len(p["segments"]) == 1 and p["segments"][0]["targets_deg"] == {"head_pitch": -20.0, "head_yaw": 30.0}
      and p["segments"][0]["frames"] == [1, len(fr) - round(c.RELEASE_S * c.FRAME_HZ) - 1])
expect_error("没有这个 tool 时报 KeyError", KeyError, lambda: plan_tool("fly", {}, start, names))

# ------------------------------------------------------------------ 1b
print("\n[1b] 通用轨迹层：左臂 当前 → A → B（两段）")
LA = ["left_shoulder_pitch", "left_shoulder_roll", "left_elbow"]
A = {"left_shoulder_pitch": math.radians(-30), "left_shoulder_roll": math.radians(20), "left_elbow": math.radians(60)}
B = {"left_shoulder_pitch": math.radians(-60), "left_elbow": math.radians(30)}            # roll 没提到 → 保持 A 的值
m = plan_motion(start, [Segment(A, 2.0, 0.5, "举到 A"), Segment(B, 1.0, 1.0, "举到 B")])
mf = m["frames"]
seg_a, seg_b = m["segments"]
end_a, end_b = mf[seg_a["frames"][1]], mf[seg_b["frames"][1]]
sl = {n: BY_NAME[n].slot for n in LA}
check("帧数 = 1 enable + (move + hold) × 2 + release",
      len(mf) == m["n_frames"] == 1 + 200 + 50 + 100 + 100 + round(c.RELEASE_S * c.FRAME_HZ), f"{len(mf)} 帧")
check("第 1 段结束到达 A，第 2 段结束到达 B，且 B 没提到的 roll 保持 A 的值",
      all(abs(q_of(end_a, sl[n]) - A[n]) < 1e-6 for n in A)
      and abs(q_of(end_b, sl["left_shoulder_pitch"]) - B["left_shoulder_pitch"]) < 1e-6
      and abs(q_of(end_b, sl["left_elbow"]) - B["left_elbow"]) < 1e-6
      and abs(q_of(end_b, sl["left_shoulder_roll"]) - A["left_shoulder_roll"]) < 1e-6)
check("第 2 段从第 1 段终点接着走（相邻帧没有跳变：每帧变化 ≤ 限速 / 100）",
      all(abs(math.degrees(q_of(b, s) - q_of(a, s))) * c.FRAME_HZ <= BY_SLOT[s].max_speed_deg_s + 1e-3
          for a, b in zip(mf, mf[1:]) for s in ARM_SDK_SLOTS))
moved = {sl[n] for n in LA}
check("段里没提到的 10 个关节（右臂、腰、头、左臂其余）每一帧都等于起始姿势",
      all(abs(q_of(f, s) - start[s]) < 1e-6 for f in mf for s in ARM_SDK_SLOTS if s not in moved))
check("release 期间关节目标停在 B，权重线性降到 0",
      all(q_of(f, s) == q_of(end_b, s) for f in mf[seg_b["frames"][1] + 1:] for s in ARM_SDK_SLOTS)
      and mf[-1]["msg"]["mode_pr"] == 0)
elbow0 = math.degrees(start[BY_NAME["left_elbow"].slot])
fast = plan_motion(start, [Segment({"left_elbow": math.radians(100.0)}, 0.5)])     # 100° 在软限位内
need = abs(100.0 - elbow0) / BY_NAME["left_elbow"].max_speed_deg_s
check(f"手臂按自己的限速（{BY_NAME['left_elbow'].max_speed_deg_s}°/s）延长 move_s，并给出警告",
      abs(fast["segments"][0]["move_s"] - round(round(need * c.FRAME_HZ) / c.FRAME_HZ, 4)) < 1e-9
      and any("left_elbow" in w and "延长" in w for w in fast["warnings"]), f"0.5 s → {fast['segments'][0]['move_s']} s")
over = plan_motion(start, [Segment({"left_elbow": math.radians(170)}, 5.0)])
check("超出关节软限位被截到限位并给出警告",
      abs(math.degrees(over["target_q"][str(BY_NAME["left_elbow"].slot)]) - BY_NAME["left_elbow"].limit_deg[1]) < 1e-3
      and any("软限位" in w for w in over["warnings"]), over["warnings"][0] if over["warnings"] else "")
expect_error("未知关节名时拒绝", ValueError, lambda: plan_motion(start, [Segment({"left_knee": 0.1}, 1.0)]))
expect_error("move_s ≤ 0 时拒绝", ValueError, lambda: plan_motion(start, [Segment({"head_yaw": 0.1}, 0.0)]))
expect_error("没有动作段时拒绝", ValueError, lambda: plan_motion(start, []))

# ------------------------------------------------------------------ 2
# 宇树官方 example/r1/high_level/r1_arm_sdk_dds_example.cpp 的 KP / KD 表（2026-11-18 核对），按槽位写死在这里，
# 防止改关节表（motion/joints.py）时不小心改了增益
OFFICIAL_GAINS = {13: (50.0, 3.0), 15: (50.0, 2.0), 16: (50.0, 2.0), 17: (40.0, 2.0), 18: (40.0, 2.0), 19: (30.0, 2.0),
                  22: (50.0, 2.0), 23: (50.0, 2.0), 24: (40.0, 2.0), 25: (40.0, 2.0), 26: (30.0, 2.0), 29: (15.0, 1.0), 30: (15.0, 1.0)}
print("\n[2] 报文格式（完整的 unitree_hg LowCmd_）与官方接管 / 释放要求")
msgs = [f["msg"] for f in fr]
check("每帧 msg 恰好是 LowCmd_ 的 5 个字段，motor_cmd 35 个，每个是 MotorCmd_ 的 7 个字段",
      all(set(m) == {"mode_pr", "mode_machine", "motor_cmd", "reserve", "crc"} and len(m["motor_cmd"]) == NUM_MOTOR_CMD
          and all(set(mc) == {"mode", "q", "dq", "tau", "kp", "kd", "reserve"} for mc in m["motor_cmd"]) for m in msgs))
check(f"35 个槽位 mode 都是 config.ARM_SDK_MOTOR_MODE（{c.ARM_SDK_MOTOR_MODE}）；mode_machine / reserve / crc 全 0",
      all(all(mc["mode"] == c.ARM_SDK_MOTOR_MODE and mc["reserve"] == 0 for mc in m["motor_cmd"])
          and m["mode_machine"] == 0 and m["reserve"] == [0, 0, 0, 0] and m["crc"] == 0 for m in msgs))
check("13 个 arm_sdk 槽位：kp/kd = 官方表，dq = tau = 0；其余 22 个槽位 q/dq/tau/kp/kd 全 0",
      all(all((m["motor_cmd"][s]["kp"], m["motor_cmd"][s]["kd"]) == OFFICIAL_GAINS[s]
              and m["motor_cmd"][s]["dq"] == 0 and m["motor_cmd"][s]["tau"] == 0 for s in ARM_SDK_SLOTS)
          and all(all(m["motor_cmd"][s][k] == 0 for k in ("q", "dq", "tau", "kp", "kd"))
                  for s in range(NUM_MOTOR_CMD) if s not in ARM_SDK_SLOTS) for m in msgs))
check("所有浮点数都是 float32 精确值（写进 DDS 不会再变）",
      all(float(np.float32(mc[k])) == mc[k] for m in msgs for mc in m["motor_cmd"] for k in ("q", "dq", "tau", "kp", "kd")))
try:
    from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_, MotorCmd_
    ok = True
    for m in (msgs[0], msgs[150], msgs[-1]):
        obj = LowCmd_(mode_pr=m["mode_pr"], mode_machine=m["mode_machine"],
                      motor_cmd=[MotorCmd_(**mc) for mc in m["motor_cmd"]], reserve=list(m["reserve"]), crc=m["crc"])
        back = LowCmd_.deserialize(obj.serialize())        # CDR 序列化 / 反序列化，只在内存里，不联网
        rebuilt = {"mode_pr": back.mode_pr, "mode_machine": back.mode_machine, "reserve": list(back.reserve), "crc": back.crc,
                   "motor_cmd": [{"mode": x.mode, "q": x.q, "dq": x.dq, "tau": x.tau, "kp": x.kp, "kd": x.kd,
                                  "reserve": x.reserve} for x in back.motor_cmd]}
        ok = ok and rebuilt == m
    check("用 unitree_sdk2py 的 LowCmd_ 序列化再反序列化，和存的逐字段完全一样", ok, f"{len(obj.serialize())} 字节/条")
except ImportError as e:
    check("用 unitree_sdk2py 的 LowCmd_ 序列化再反序列化", False, f"unitree_sdk2py 不可用：{e}")
check("官方·接管：第一帧在同一条消息里 = 权重 100 + 13 个关节 q = 实测 + 增益已写入",
      msgs[0]["mode_pr"] == 100 and all(abs(msgs[0]["motor_cmd"][s]["q"] - start[s]) < 1e-6
                                        and msgs[0]["motor_cmd"][s]["kp"] > 0 for s in ARM_SDK_SLOTS))
steps = [b["mode_pr"] - a["mode_pr"] for a, b in zip(msgs, msgs[1:])]
rel = [m["mode_pr"] for f, m in zip(fr, msgs) if f["phase"] == "release"]
check("官方·释放：权重从不跳降（相邻两帧最多降 1），release 用 1 s（100 帧 @100 Hz）线性降到 0",
      min(steps) >= -1 and max(steps) <= 0 and len(rel) == round(c.RELEASE_S * c.FRAME_HZ) and rel[-1] == 0
      and all(abs(w - round(100 * (1 - (k + 1) / len(rel)))) <= 1 for k, w in enumerate(rel)), f"release 权重 {rel[0]}→{rel[-1]}")

# ------------------------------------------------------------------ 3
print("\n[3] 存盘、审核与发送（发送目标换成一个记录器，不连仿真）")
sent: list[dict] = []
pose = {"q": q0.copy()}
tmpdir = Path(tempfile.mkdtemp(prefix="r1_plans_"))
mgr = ActionManager(deliver=sent.append, get_joint_angles=lambda: pose["q"].copy(), joint_names=names,
                    target="记录器", pose_source="测试", plan_dir=tmpdir, review=True, frame_period=0.0)
s = look(mgr, 30, -20, 1.5, 2.0)
time.sleep(0.05)
on_disk = json.loads(Path(s["file"]).read_text(encoding="utf-8"))
check("审核开：生成后状态\"待审核\"，一帧都没发", s["status"] == "pending" and not sent)
check("计划文件已写入、能解析，帧数一致", Path(s["file"]).is_file() and len(on_disk["frames"]) == s["n_frames"],
      f"{Path(s['file']).name}，{Path(s['file']).stat().st_size // 1024} KB")
mgr.approve(s["id"])
mgr.wait(5)
st = mgr._get(s["id"])
log1 = read_jsonl(st["sent_file"])
check("确认发送后全部发完，状态\"已完成\"", st["status"] == "done" and st["sent"] == s["n_frames"], f"{st['sent']} 帧")
check("发出去的消息 = 计划文件里每帧的 msg", sent == [f["msg"] for f in on_disk["frames"]])
check("发送记录 .sent.jsonl 一条不少，内容和发出去的完全一样", [e["msg"] for e in log1] == sent
      and all(e["source"] == "plan" for e in log1), f"{len(log1)} 行，{Path(st['sent_file']).name}")
try:
    mgr.approve(s["id"])
    check("已完成的计划不能再发", False)
except ActionError:
    check("已完成的计划不能再发", True)

s2 = look(mgr, -10, 10)
check("拒绝：待审核 → 已拒绝", mgr.reject(s2["id"])["status"] == "rejected")

sent.clear()
mgr.set_review(False)
s3 = look(mgr, 10, 0)
mgr.wait(5)
check("审核关：生成后立即发送并完成", mgr._get(s3["id"])["status"] == "done" and len(sent) == s3["n_frames"])
mgr.set_review(True)

s4 = look(mgr, 20, 0)
Path(s4["file"]).write_text(Path(s4["file"]).read_text(encoding="utf-8").replace('"mode_pr":100', '"mode_pr":99', 1), encoding="utf-8")
try:
    mgr.approve(s4["id"])
    check("计划文件被改过：拒绝发送", False)
except ActionError as e:
    check("计划文件被改过：拒绝发送", mgr._get(s4["id"])["status"] == "failed", str(e))

s5 = look(mgr, 20, 0)
pose["q"][HEAD_YAW] += math.radians(10)            # 生成之后机器人的头转了 10°
try:
    mgr.approve(s5["id"])
    check("机器人姿势变了：拒绝发送", False)
except ActionError as e:
    check("机器人姿势变了：拒绝发送", mgr._get(s5["id"])["status"] == "failed", str(e))
pose["q"] = q0.copy()

sent.clear()
slow = ActionManager(deliver=sent.append, get_joint_angles=lambda: pose["q"].copy(), joint_names=names,
                     target="记录器", pose_source="测试", plan_dir=tmpdir, review=True, frame_period=0.002)
s6 = look(slow, 30, 0)
slow.approve(s6["id"])
time.sleep(0.1)
slow.abort()
slow.wait(5)
st6 = slow._get(s6["id"])
log6 = read_jsonl(st6["sent_file"])
plan_part = [e for e in log6 if e["source"] == "plan"]
rel_part = [e for e in log6 if e["source"] == "abort_release"]
last_plan_msg = plan_part[-1]["msg"]
check("中止：计划剩下的帧不再发，状态\"已中止\"", st6["status"] == "aborted" and 0 < st6["sent"] < s6["n_frames"],
      f"发出计划帧 {st6['sent']}/{s6['n_frames']}")
check("中止后改发平滑释放：100 帧，权重从 100 线性降到 0，最后一条是 0",
      len(rel_part) == round(c.RELEASE_S * c.FRAME_HZ) == st6["release_frames"] and rel_part[-1]["msg"]["mode_pr"] == 0
      and all(b["msg"]["mode_pr"] <= a["msg"]["mode_pr"] for a, b in zip([plan_part[-1]] + rel_part, rel_part)),
      f"{[e['msg']['mode_pr'] for e in rel_part[:3]]} … {rel_part[-1]['msg']['mode_pr']}")
check("释放期间除权重外每个字段都和最后一条计划帧相同（关节停在原处）",
      all({**e["msg"], "mode_pr": None} == {**last_plan_msg, "mode_pr": None} for e in rel_part))
check("发送记录包含计划帧 + 释放帧，和实际发出的一致", [e["msg"] for e in log6] == sent)

print("\n[3b] 孪生模式（deliver=None，对真机只读）")
twin = ActionManager(deliver=None, get_joint_angles=lambda: q0.copy(), joint_names=names,
                     target="真机（未启用）", pose_source="静态站姿", plan_dir=tmpdir, review=True, frame_period=0.0)
t1 = look(twin, 30, -20, 1.5, 2.0)
t1_plan = json.loads(Path(t1["file"]).read_text(encoding="utf-8"))
check("同样能生成并存盘，帧和仿真模式算出来的一样（只差元数据）",
      t1_plan["frames"] == on_disk["frames"] and t1_plan["start_pose_source"] == "静态站姿")
try:
    twin.approve(t1["id"])
    check("确认发送被拒绝，计划仍是\"待审核\"", False)
except ActionError as e:
    check("确认发送被拒绝，计划仍是\"待审核\"", twin._get(t1["id"])["status"] == "pending", str(e))
twin.set_review(False)
t2 = look(twin, 10, 0)
check("审核关也不会发送，停在\"待审核\"，没有发送记录",
      t2["status"] == "pending" and twin.status()["can_send"] is False and not Path(t2["sent_file"]).exists())

# ------------------------------------------------------------------ 4
print("\n[4] 在仿真里执行（不开线程：每条消息之后推进 5 个物理步 = 10 ms）")
sim.reset()
for _ in range(500):                                # 先站 1 s
    sim.step()
q = sim.joint_angles()
p = plan_look({s: float(q[s]) for s in ARM_SDK_SLOTS}, names, 40, -20, 1.5, 2.0)
per = round(1 / c.FRAME_HZ / sim_c.TIMESTEP)
hold_err = worst_tilt = worst_other = 0.0
q_start = q.copy()
legs = [s.slot for s in r1.slots if not s.placeholder and s.slot <= 12]
for f in p["frames"]:
    sim.receive_arm_sdk(f["msg"])
    for _ in range(per):
        sim.step()
    q = sim.joint_angles()
    worst_tilt = max(worst_tilt, tilt_deg(sim.data.qpos))
    worst_other = max(worst_other, max(abs(math.degrees(q[s] - q_start[s])) for s in others + legs))
    if f["phase"] == "hold":
        hold_err = max(hold_err, abs(math.degrees(q[29]) + 20), abs(math.degrees(q[30]) - 40))
for _ in range(500):                                # release 之后再等 1 s
    sim.step()
q = sim.joint_angles()
check("hold 阶段头跟上目标（误差 < 3°）", hold_err < 3, f"最大 {hold_err:.1f}°")
check("release 后头回到正前方（< 2°）", abs(math.degrees(q[29] - q_start[29])) < 2 and abs(math.degrees(q[30] - q_start[30])) < 2,
      f"俯仰 {math.degrees(q[29]):+.1f}° 偏航 {math.degrees(q[30]):+.1f}°")
check("全程身体倾斜 < 3°", worst_tilt < 3, f"最大 {worst_tilt:.2f}°")
check("手臂、腰、腿全程偏离起始 < 2°（只有头在动）", worst_other < 2, f"最大 {worst_other:.2f}°")
check("动作结束后 arm_sdk 权重为 0", sim.stand_in.arm_w == 0.0)

# ------------------------------------------------------------------ 5
print("\n[5] 接收端超时")
sim.receive_arm_sdk(p["frames"][200]["msg"])      # 一条权重 100 的消息，然后再也不发
for _ in range(round(0.5 / sim_c.TIMESTEP)):
    sim.step()
w_mid = sim.stand_in.arm_w
for _ in range(round((sim_c.ARM_SDK_TIMEOUT_S + 1 / sim_c.ARM_SDK_FADE_RATE) / sim_c.TIMESTEP)):
    sim.step()
check(f"{sim_c.ARM_SDK_TIMEOUT_S} s 内保持最后一条，之后权重降到 0", w_mid == 1.0 and sim.stand_in.arm_w == 0.0,
      f"0.5 s 时 {w_mid}，之后 {sim.stand_in.arm_w}")

print()
if failed:
    print(f"❌ {failed} 条断言没过")
    sys.exit(1)
print("✅ 全部通过")
