"""
R1 真机底层状态：订阅 DDS 话题 rt/lowstate（只读，这个类不发任何东西），缓存最新一份。孪生模式（DEVICE=r1）专用。

    R1 运控（约 500 Hz）                  DDS 回调线程: R1StateSource._on_msg               任意线程
    ────────────────────                  ──────────────────────────────────                ────────
    LowState_ ──── rt/lowstate ─────▶     取出 35 个槽位的 q / dq / tau_est / motorstate、    latest() → R1State
                                          IMU 四元数 / rpy、mode_machine、tick              age() / hz()
                                          加锁覆盖 self._state ── 只保留最新一份 ──▶

和 ingestion/camera/r1/source.py 一样只缓存"最新一份"：状态过时就没有价值。
下标就是槽位号，和 robot_view.model 的 read/write_joint_angles 直接对得上（35 个数）。
谁在用：robot.py 的 TwinRobot（3D 回显、动作起始姿势、发送安全检查）。

motorstate：每个电机的状态码，0 = 正常。参考项目把"上半身任一电机 motorstate != 0"当作必须立即停止并释放的故障
（robot.py 的发送安全检查会用它）。这条约定我没有在宇树官方文档里核对过。

用法:
    src = R1StateSource("en7"); src.start()
    s = src.latest()            # 还没收到时是 None
    if s and src.fresh(): q = s.q      # 35 个关节角（弧度）
    src.stop()
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Optional

import numpy as np

from . import config

log = logging.getLogger("robot_view.twin.state")

NUM_MOTOR = 35   # unitree_hg LowState_.motor_state 的长度


@dataclass(frozen=True)
class R1State:
    q: np.ndarray            # (35,) 关节角，弧度
    dq: np.ndarray           # (35,) 角速度，rad/s
    tau_est: np.ndarray      # (35,) 估计力矩，N·m
    motorstate: np.ndarray   # (35,) 电机状态码，0 = 正常
    imu_quat: np.ndarray     # (4,) w, x, y, z
    imu_rpy: np.ndarray      # (3,) 横滚 / 俯仰 / 偏航，弧度
    mode_machine: int
    tick: int


class R1StateSource:
    def __init__(self, iface: str, domain_id: int = config.DOMAIN_ID, topic: str = config.TOPIC_LOWSTATE):
        self.iface = iface
        self.domain_id = domain_id
        self.topic = topic
        self._state: Optional[R1State] = None
        self._t_rx = 0.0                  # 最近一条的接收时刻（monotonic），0 = 从没收到
        self._count = 0
        self._win_t, self._win_n, self._hz = time.monotonic(), 0, 0.0
        self._lock = threading.Lock()
        self._sub = None

    def start(self) -> None:
        # 依赖 unitree_sdk2py，放在这里导入：只有孪生模式才需要装 SDK
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
        from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowState_

        ChannelFactoryInitialize(self.domain_id, self.iface)   # 进程内单例，重复调用无副作用
        self._sub = ChannelSubscriber(self.topic, LowState_)
        self._sub.Init(self._on_msg, config.DDS_QUEUE_DEPTH)
        log.info("订阅 %s（DDS 域 %d，网卡 %s），等待真机状态…", self.topic, self.domain_id, self.iface)

    def _on_msg(self, msg) -> None:
        ms = msg.motor_state
        n = min(NUM_MOTOR, len(ms))
        q, dq, tau, code = (np.zeros(NUM_MOTOR) for _ in range(4))
        for i in range(n):
            m = ms[i]
            q[i], dq[i], tau[i], code[i] = m.q, m.dq, m.tau_est, m.motorstate
        imu = msg.imu_state
        state = R1State(q=q, dq=dq, tau_est=tau, motorstate=code.astype(int),
                        imu_quat=np.array(imu.quaternion, dtype=float), imu_rpy=np.array(imu.rpy, dtype=float),
                        mode_machine=int(msg.mode_machine), tick=int(msg.tick))
        now = time.monotonic()
        with self._lock:
            first = self._t_rx == 0.0
            self._state, self._t_rx = state, now
            self._count += 1
            self._win_n += 1
            if now - self._win_t >= 1.0:      # 每秒更新一次接收频率
                self._hz = self._win_n / (now - self._win_t)
                self._win_t, self._win_n = now, 0
        if first:
            log.info("收到第一条 %s（mode_machine=%d）", self.topic, state.mode_machine)

    def latest(self) -> Optional[R1State]:
        with self._lock:
            return self._state

    def age(self) -> float:
        """距上一条多少秒；从没收到过返回无穷大。"""
        with self._lock:
            return time.monotonic() - self._t_rx if self._t_rx else float("inf")

    def fresh(self) -> bool:
        return self.age() < config.STALE_S

    def hz(self) -> float:
        with self._lock:
            return self._hz if time.monotonic() - self._t_rx < 1.0 else 0.0

    def stop(self) -> None:
        if self._sub is not None:
            self._sub.Close()
            self._sub = None
