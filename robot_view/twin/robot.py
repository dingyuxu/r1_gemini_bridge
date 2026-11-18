"""
数字孪生：把真机上报的状态回显成 3D 姿态，给动作规划提供真机实测关节角，并在发送期间做安全检查。不跑物理。

    rt/lowstate ──▶ state.py 的 R1StateSource（最新一份）
                       │
                       ├─ get_frame()（网页每秒约 30 次）
                       │     write_joint_angles(35 个实测关节角) → qpos
                       │     骨盆朝向 = IMU 四元数去掉偏航（只保留横滚 / 俯仰，让机器人在画面里始终面朝同一方向）
                       │     mj_forward → 骨盆上下挪到最低的碰撞体刚好贴地 → mj_forward → 各零件位姿
                       │
                       ├─ joint_angles()   动作规划的起始姿势、发送前核对；状态不新鲜时抛错（不拿旧数据规划）
                       │
                       └─ check_safe()     发送线程每帧调用一次，返回问题描述就中止并平滑释放：
                             ① rt/lowstate 断了（超过 STALE_S 没收到）
                             ② 上半身任一电机 motorstate != 0（参考项目的约定：电机报错就立即停止并释放）
                             ③ 跟踪误差：权重 ≥ 90% 时，指令角和实测角差 > TRACK_ERR_DEG 持续 TRACK_ERR_S

画面上骨盆的水平位置固定在原点、高度按"脚贴地"算：R1 只报关节角和 IMU，不报自己在房间里的位置。
机器人被吊起来时，画面上仍然是站在地上的。
"""
from __future__ import annotations

import math
import threading
import time
from typing import Optional

import mujoco
import numpy as np

from ..actions.arm_sdk import ARM_SDK_SLOTS
from ..model import R1Model
from ..pose import lowest_point_z, place_standing
from ..scene_export import body_poses
from . import config
from .sender import ArmSdkPublisher
from .state import R1StateSource


def level_quat(quat) -> np.ndarray:
    """四元数 (w, x, y, z) → 只保留横滚 / 俯仰、偏航置 0 的四元数。"""
    w, x, y, z = quat
    roll = math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
    pitch = math.asin(max(-1.0, min(1.0, 2 * (w * y - z * x))))
    cr, sr, cp, sp = math.cos(roll / 2), math.sin(roll / 2), math.cos(pitch / 2), math.sin(pitch / 2)
    return np.array([cr * cp, sr * cp, cr * sp, -sr * sp])


class TwinRobot:
    def __init__(self, r1: R1Model, state: R1StateSource, sender: Optional[ArmSdkPublisher]):
        self.r1 = r1
        self.state = state
        self.sender = sender
        self.data = mujoco.MjData(r1.model)
        self._lock = threading.Lock()
        self._t0 = time.monotonic()
        self._track_bad_since: Optional[float] = None
        place_standing(r1, self.data)                    # 收到第一条状态之前，先显示站姿
        self._fallback = body_poses(self.data)
        self._names = {s: r1.slots[s].actuator for s in ARM_SDK_SLOTS}

    # ---------------------------------------------------------------- 回显
    def get_frame(self) -> dict:
        s = self.state.latest()
        age = self.state.age()
        info = {
            "t": round(time.monotonic() - self._t0, 3), "rtf": 0.0,
            "arm_w": round(self.sender.last_weight(), 3) if self.sender else 0.0,
            "connected": s is not None and self.state.fresh(),
            "lowstate_hz": round(self.state.hz(), 1),
            "lowstate_age": None if math.isinf(age) else round(age, 3),
        }
        if s is None:
            return {**info, **self._fallback}
        m, d = self.r1.model, self.data
        with self._lock:
            self.r1.write_joint_angles(d, s.q)
            d.qpos[0:3] = (0.0, 0.0, m.qpos0[2])
            d.qpos[3:7] = level_quat(s.imu_quat) if np.linalg.norm(s.imu_quat) > 0.5 else (1, 0, 0, 0)
            mujoco.mj_forward(m, d)
            d.qpos[2] -= lowest_point_z(m, d)
            mujoco.mj_forward(m, d)
            poses = body_poses(d)
        return {**info, **poses}

    # ---------------------------------------------------------------- 给动作下发用
    def joint_angles(self) -> np.ndarray:
        s = self.state.latest()
        if s is None or not self.state.fresh():
            age = self.state.age()
            raise RuntimeError("没有新鲜的 rt/lowstate（" + ("从没收到过" if math.isinf(age) else f"{age:.1f} s 没收到") +
                               "），真机没连上或没开机？")
        return s.q.copy()

    def check_safe(self) -> Optional[str]:
        """发送前和发送中每帧调用：返回 None = 可以继续；返回字符串 = 问题描述（要中止并平滑释放）。"""
        if not self.state.fresh():
            return f"rt/lowstate 中断（{self.state.age():.2f} s 没收到）"
        s = self.state.latest()
        bad = [slot for slot in ARM_SDK_SLOTS if s.motorstate[slot] != 0]
        if bad:
            return "电机报错：" + "，".join(f"{self._names[b]} motorstate={int(s.motorstate[b])}" for b in bad)
        last = self.sender.last_msg if self.sender else None
        if last is None or last["mode_pr"] < config.TRACK_MIN_MODE_PR:
            self._track_bad_since = None
            return None
        errs = {slot: abs(math.degrees(last["motor_cmd"][slot]["q"] - s.q[slot])) for slot in ARM_SDK_SLOTS}
        worst = max(errs, key=errs.get)
        if errs[worst] <= config.TRACK_ERR_DEG:
            self._track_bad_since = None
            return None
        now = time.monotonic()
        if self._track_bad_since is None:
            self._track_bad_since = now
        elif now - self._track_bad_since > config.TRACK_ERR_S:
            return (f"跟踪误差过大：{self._names[worst]} 指令和实测差 {errs[worst]:.0f}°，"
                    f"超过 {config.TRACK_ERR_DEG:.0f}° 已持续 {config.TRACK_ERR_S} s")
        return None
