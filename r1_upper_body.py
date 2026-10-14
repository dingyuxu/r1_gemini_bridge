"""
R1 上半身独立控制（Dev 模式 / 运控器已释放时使用）。

原理：按官方 example/r1/low_level/r1_A5_low_level_example.py 的方式，直接往 rt/lowcmd
发 500 Hz 的关节位置指令，但 **只给手臂 + 头部的电机槽位写 mode=1**，腿和腰的 motor_cmd
永远保持 mode=0 / kp=0 / kd=0（= 不下发任何力矩），所以下半身不可能被这段代码驱动。

安全设计：
  * 启动前只读检查：MotionSwitcher 已释放、rt/lowcmd 没有别的发布者、lowstate 正常。
  * 第一帧目标 = 当前实际关节角，之后所有运动都是从当前姿态**慢速插值**过去。
  * Kp 用官方例程的一半以内，另有每周期最大角速度限制和关节角限位。
  * 停止时先插值回起始姿态，再把 kp 渐降到 0，最后 mode=0 释放 —— 手臂不会"掉"下来。
  * 看门狗：lowstate 超过 0.5 s 没更新就立刻释放。
  * 在任何时刻断言腿/腰槽位 mode==0；一旦不满足直接抛异常停止发布。

HG LowCmd_ 的 35 个 motor 槽位中，R1 使用：
  腿 0-11、腰 12-13、左臂 15-19(+20,21 A7)、右臂 22-26(+27,28 A7)、头 29(pitch) 30(yaw)
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field

import numpy as np

log = logging.getLogger("r1upper")

# ---- 槽位定义 ----
LEG_WAIST_SLOTS = list(range(0, 14))                       # 永远不碰
LEFT_ARM_A5 = [15, 16, 17, 18, 19]                         # ShoulderPitch/Roll/Yaw, Elbow, WristRoll
RIGHT_ARM_A5 = [22, 23, 24, 25, 26]
LEFT_ARM_A7_EXTRA = [20, 21]                               # WristPitch/Yaw
RIGHT_ARM_A7_EXTRA = [27, 28]
HEAD = [29, 30]                                            # pitch, yaw

L_SH_PITCH, L_SH_ROLL, L_SH_YAW, L_ELBOW, L_WRIST_ROLL = LEFT_ARM_A5
R_SH_PITCH, R_SH_ROLL, R_SH_YAW, R_ELBOW, R_WRIST_ROLL = RIGHT_ARM_A5
HEAD_PITCH, HEAD_YAW = HEAD

# 官方例程 Kp=100(臂)/50(腕,头) Kd=2；这里减半，够用且更柔
KP_ARM, KD_ARM = 50.0, 2.0
KP_WRIST, KD_WRIST = 25.0, 1.5
KP_HEAD, KD_HEAD = 25.0, 1.0

# 保守的关节限位 [rad]（比机械限位小），超出直接夹住
JOINT_LIMITS = {
    L_SH_PITCH: (-2.6, 2.6), R_SH_PITCH: (-2.6, 2.6),
    L_SH_ROLL: (-0.3, 2.0),  R_SH_ROLL: (-2.0, 0.3),
    L_SH_YAW: (-2.0, 2.0),   R_SH_YAW: (-2.0, 2.0),
    L_ELBOW: (-0.2, 2.2),    R_ELBOW: (-0.2, 2.2),
    L_WRIST_ROLL: (-1.5, 1.5), R_WRIST_ROLL: (-1.5, 1.5),
    HEAD_PITCH: (-0.5, 0.5), HEAD_YAW: (-1.0, 1.0),
}
MAX_JOINT_SPEED = 1.5      # rad/s，每周期允许的最大目标变化
CONTROL_DT = 0.002         # 500 Hz，与官方例程一致
STATE_TIMEOUT = 0.5        # lowstate 断流多久算失联


@dataclass
class UpperBodyConfig:
    iface: str = "en7"
    arm_dof: int = 5                     # 5 = A5 机型，7 = A7
    use_head: bool = True
    release_mode_if_needed: bool = False  # True 时会调用 MotionSwitcher.ReleaseMode()（只会"关"运控，不会"开"）
    extra_slots: list[int] = field(default_factory=list)


class R1UpperBody:
    def __init__(self, cfg: UpperBodyConfig):
        self.cfg = cfg
        self.slots = LEFT_ARM_A5 + RIGHT_ARM_A5
        if cfg.arm_dof == 7:
            self.slots += LEFT_ARM_A7_EXTRA + RIGHT_ARM_A7_EXTRA
        if cfg.use_head:
            self.slots += HEAD
        self.slots = sorted(set(self.slots + list(cfg.extra_slots)))
        assert not (set(self.slots) & set(LEG_WAIST_SLOTS)), "refusing to control leg/waist slots"

        self._state = None
        self._state_ts = 0.0
        self._mode_machine = None
        self._target: dict[int, float] = {}
        self._gain_scale = 0.0           # 0..1，软启动/软停止
        self._lock = threading.Lock()
        self._thread = None
        self._stop = threading.Event()
        self._pub = None
        self._crc = None
        self._cmd = None
        self.active = False

    # ------------------------------------------------------------ 只读检查
    def preflight(self) -> dict:
        """全部只读。返回诊断字典；任何一项不满足都不要调用 start()。"""
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
        from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowState_
        from unitree_sdk2py.comm.motion_switcher.motion_switcher_client import MotionSwitcherClient
        from unitree_sdk2py.go2.robot_state.robot_state_client import RobotStateClient

        ChannelFactoryInitialize(0, self.cfg.iface)
        report: dict = {}

        rs = RobotStateClient(); rs.SetTimeout(3.0); rs.Init()
        _, lst = rs.ServiceList()
        svc = {s.name: s.status for s in (lst or [])}
        report["ai_sport_running"] = svc.get("ai_sport") == 0
        report["r1_arm_example_running"] = svc.get("r1_arm_example") == 0

        ms = MotionSwitcherClient(); ms.SetTimeout(3.0); ms.Init()
        code, res = ms.CheckMode()
        report["motion_switcher"] = (res or {}).get("name") if code == 0 else f"err {code}"

        # 谁在发 rt/lowcmd？（如果已有别的发布者，说明有程序在控制关节，不能再加一个）
        try:
            from cyclonedds.domain import DomainParticipant
            from cyclonedds.builtin import BuiltinDataReader, BuiltinTopicDcpsPublication
            dp = DomainParticipant(0)
            rd = BuiltinDataReader(dp, BuiltinTopicDcpsPublication)
            time.sleep(1.5)
            report["lowcmd_publishers"] = sum(1 for s in rd.take(N=500) if s.topic_name == "rt/lowcmd")
        except Exception as e:  # noqa: BLE001
            report["lowcmd_publishers"] = f"unknown ({e})"

        # lowstate：确认在流、读当前关节角、推断 A5/A7
        got = {}
        def cb(msg: LowState_):
            got["msg"] = msg; got["ts"] = time.monotonic()
        sub = ChannelSubscriber("rt/lowstate", LowState_); sub.Init(cb, 10)
        t0 = time.monotonic()
        while "msg" not in got and time.monotonic() - t0 < 3.0:
            time.sleep(0.05)
        if "msg" not in got:
            report["lowstate"] = "NO DATA"
        else:
            m = got["msg"]
            report["lowstate"] = "ok"
            report["mode_machine"] = m.mode_machine
            report["imu_rpy_deg"] = [round(math.degrees(x), 1) for x in m.imu_state.rpy]
            q = {i: round(m.motor_state[i].q, 3) for i in range(35)}
            report["q_arms_head"] = {i: q[i] for i in self.slots}
            report["q_legs"] = {i: q[i] for i in LEG_WAIST_SLOTS}
            # A7 的 20/21/27/28 槽位会有温度/模式读数；A5 上通常全 0
            extra = [20, 21, 27, 28]
            report["a7_slots_alive"] = any(m.motor_state[i].temperature != 0 or m.motor_state[i].mode != 0 for i in extra)
            report["leg_motor_modes"] = [m.motor_state[i].mode for i in LEG_WAIST_SLOTS]

        report["ok_to_start"] = (
            report["lowstate"] == "ok"
            and not report["ai_sport_running"]
            and report.get("lowcmd_publishers") == 0
        )
        return report

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelPublisher, ChannelSubscriber
        from unitree_sdk2py.idl.default import unitree_hg_msg_dds__LowCmd_
        from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_, LowState_
        from unitree_sdk2py.utils.crc import CRC
        from unitree_sdk2py.comm.motion_switcher.motion_switcher_client import MotionSwitcherClient

        ChannelFactoryInitialize(0, self.cfg.iface)

        ms = MotionSwitcherClient(); ms.SetTimeout(3.0); ms.Init()
        code, res = ms.CheckMode()
        if code == 0 and (res or {}).get("name"):
            if not self.cfg.release_mode_if_needed:
                raise RuntimeError(f"MotionSwitcher still reports '{res['name']}'. "
                                   "Switch the robot to Dev mode with the remote, or set release_mode_if_needed=True.")
            log.warning("MotionSwitcher reports %r -> ReleaseMode()", res["name"])
            ms.ReleaseMode(); time.sleep(1.0)

        self._crc = CRC()
        self._cmd = unitree_hg_msg_dds__LowCmd_()
        self._sub = ChannelSubscriber("rt/lowstate", LowState_)
        self._sub.Init(self._on_state, 10)
        t0 = time.monotonic()
        while self._state is None and time.monotonic() - t0 < 3.0:
            time.sleep(0.02)
        if self._state is None:
            raise RuntimeError("no rt/lowstate data")

        # 初始目标 = 当前姿态；增益从 0 慢慢升
        with self._lock:
            self._target = {i: float(self._state.motor_state[i].q) for i in self.slots}
            self._home = dict(self._target)
            self._gain_scale = 0.0
        self._pub = ChannelPublisher("rt/lowcmd", LowCmd_)
        self._pub.Init()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="r1upper")
        self._thread.start()
        self.active = True
        self._ramp_gain(1.0, 1.5)
        log.info("R1 upper body active: slots=%s", self.slots)

    def stop(self, go_home: bool = True) -> None:
        if not self.active:
            return
        try:
            if go_home:
                self.move_to(self._home, duration=2.0)
            self._ramp_gain(0.0, 1.5)
        finally:
            self._stop.set()
            if self._thread:
                self._thread.join(timeout=1.0)
            self._publish(release=True)   # 最后一帧：全部 mode=0
            self.active = False
            log.info("R1 upper body released")

    # ------------------------------------------------------------ 运动 API
    def move_to(self, targets: dict[int, float], duration: float = 1.5) -> None:
        """把若干关节从当前目标线性插值到 targets（弧度），阻塞 duration 秒。"""
        bad = set(targets) - set(self.slots)
        if bad:
            raise ValueError(f"slots not controllable: {sorted(bad)}")
        with self._lock:
            start = dict(self._target)
        steps = max(1, int(duration / 0.02))
        for k in range(1, steps + 1):
            a = k / steps
            with self._lock:
                for i, qt in targets.items():
                    self._target[i] = start[i] + (qt - start[i]) * a
            time.sleep(0.02)
            if self._stop.is_set():
                return

    def hold(self, seconds: float) -> None:
        time.sleep(seconds)

    def wave_right(self, cycles: int = 2, amplitude_deg: float = 20.0) -> None:
        """右手挥手：抬肩、屈肘，然后肘关节小幅摆动，最后回到原位。"""
        q0 = dict(self._home)
        up = {
            R_SH_PITCH: -1.6,          # 上臂抬到接近水平偏上
            R_SH_ROLL: -0.4,           # 稍向外
            R_ELBOW: 1.3,              # 屈肘
            R_WRIST_ROLL: 0.0,
        }
        self.move_to(up, duration=1.8)
        amp = math.radians(amplitude_deg)
        for _ in range(cycles):
            self.move_to({R_ELBOW: up[R_ELBOW] - amp}, duration=0.45)
            self.move_to({R_ELBOW: up[R_ELBOW] + amp * 0.3}, duration=0.45)
        self.move_to(up, duration=0.4)
        self.move_to({i: q0[i] for i in up}, duration=1.8)

    def nod(self, times: int = 2) -> None:
        q0 = self._home[HEAD_PITCH]
        for _ in range(times):
            self.move_to({HEAD_PITCH: q0 + 0.25}, duration=0.4)
            self.move_to({HEAD_PITCH: q0}, duration=0.4)

    # ------------------------------------------------------------ 内部
    def _on_state(self, msg) -> None:
        self._state = msg
        self._state_ts = time.monotonic()
        self._mode_machine = msg.mode_machine

    def _ramp_gain(self, to: float, duration: float) -> None:
        with self._lock:
            start = self._gain_scale
        steps = max(1, int(duration / 0.02))
        for k in range(1, steps + 1):
            with self._lock:
                self._gain_scale = start + (to - start) * k / steps
            time.sleep(0.02)

    def _gains(self, slot: int) -> tuple[float, float]:
        if slot in (L_WRIST_ROLL, R_WRIST_ROLL) or slot in LEFT_ARM_A7_EXTRA + RIGHT_ARM_A7_EXTRA:
            return KP_WRIST, KD_WRIST
        if slot in HEAD:
            return KP_HEAD, KD_HEAD
        return KP_ARM, KD_ARM

    def _loop(self) -> None:
        last_q = None
        next_t = time.monotonic()
        while not self._stop.is_set():
            next_t += CONTROL_DT
            if time.monotonic() - self._state_ts > STATE_TIMEOUT:
                log.error("lowstate timeout -> release")
                self._publish(release=True)
                self._stop.set()
                break
            with self._lock:
                tgt = dict(self._target)
                g = self._gain_scale
            # 速度限幅 + 关节限位
            if last_q is None:
                last_q = dict(tgt)
            for i in self.slots:
                lo, hi = JOINT_LIMITS.get(i, (-math.pi, math.pi))
                q = min(max(tgt[i], lo), hi)
                dq_max = MAX_JOINT_SPEED * CONTROL_DT
                q = min(max(q, last_q[i] - dq_max), last_q[i] + dq_max)
                last_q[i] = q
            self._publish(q=last_q, gain=g)
            dt = next_t - time.monotonic()
            if dt > 0:
                time.sleep(dt)

    def _publish(self, q: dict[int, float] | None = None, gain: float = 0.0, release: bool = False) -> None:
        cmd = self._cmd
        cmd.mode_pr = 0
        cmd.mode_machine = self._mode_machine or 0
        for i in range(35):
            mc = cmd.motor_cmd[i]
            if not release and i in self.slots:
                kp, kd = self._gains(i)
                mc.mode = 1
                mc.q = float(q[i]); mc.dq = 0.0; mc.tau = 0.0
                mc.kp = kp * gain; mc.kd = kd * max(gain, 0.2)   # 阻尼保留一点，避免抖
            else:
                mc.mode = 0; mc.q = 0.0; mc.dq = 0.0; mc.tau = 0.0; mc.kp = 0.0; mc.kd = 0.0
        # 硬断言：腿/腰槽位必须是零指令
        for i in LEG_WAIST_SLOTS:
            mc = cmd.motor_cmd[i]
            if mc.mode != 0 or mc.kp != 0.0 or mc.kd != 0.0 or mc.tau != 0.0:
                self._stop.set()
                raise RuntimeError(f"SAFETY: leg/waist slot {i} would receive a command")
        cmd.crc = self._crc.Crc(cmd)
        self._pub.Write(cmd)
