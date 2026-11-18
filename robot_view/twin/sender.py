"""
真机发送端：把一条 LowCmd_（dict，格式见 robot_view/actions/arm_sdk.py）写成 SDK 的 unitree_hg LowCmd_，发布到 rt/arm_sdk。

    ActionManager 发送线程（100 Hz）                       本模块                                  R1 运控
    ────────────────────────────────                       ──────────────────────────────          ─────────
    deliver(msg dict) ── ArmSdkPublisher.send(msg) ──▶     逐字段拷进同一个 LowCmd_ 对象：         ── rt/arm_sdk ──▶  按 mode_pr 权重
                                                           mode_pr / mode_machine / 35 个            接管上半身 13 个关节
                                                           motor_cmd 的 7 个字段 / reserve / crc
                                                           ChannelPublisher.Write()

只做格式转换和发布，不改任何数值：发出去的就是计划文件 / 发送记录里那条（数值本来就是 float32 精确值）。
crc 按 msg 里的写（0）：官方 R1 的 ArmSdk 发布器不计算 CRC。
节奏、接管 / 释放、安全检查都由上层（ActionManager、TwinRobot.check_safe）负责，这里不管。

用法:
    pub = ArmSdkPublisher("en7"); pub.start()
    pub.send(frame["msg"])
"""
from __future__ import annotations

import logging
import threading
from typing import Optional

from . import config

log = logging.getLogger("robot_view.twin.sender")


class ArmSdkPublisher:
    def __init__(self, iface: str, domain_id: int = config.DOMAIN_ID, topic: str = config.TOPIC_ARM_SDK):
        self.iface = iface
        self.domain_id = domain_id
        self.topic = topic
        self._pub = None
        self._msg = None
        self._lock = threading.Lock()
        self.last_msg: Optional[dict] = None   # 最后一条成功发出的消息（安全检查用）
        self.count = 0

    def start(self) -> None:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelPublisher
        from unitree_sdk2py.idl.default import unitree_hg_msg_dds__LowCmd_
        from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_

        ChannelFactoryInitialize(self.domain_id, self.iface)   # 进程内单例，和 rt/lowstate 订阅共用
        self._pub = ChannelPublisher(self.topic, LowCmd_)
        self._pub.Init()
        self._msg = unitree_hg_msg_dds__LowCmd_()               # 复用一个对象，每帧覆盖全部字段
        log.warning("真机发送端已就绪：%s（DDS 域 %d，网卡 %s）", self.topic, self.domain_id, self.iface)

    def send(self, msg: dict) -> None:
        """发布一条 LowCmd_。发布失败抛 RuntimeError（ActionManager 会中止并尝试平滑释放）。"""
        if self._pub is None:
            raise RuntimeError("真机发送端还没 start()")
        m = self._msg
        m.mode_pr = msg["mode_pr"]
        m.mode_machine = msg["mode_machine"]
        for i, c in enumerate(msg["motor_cmd"]):
            mc = m.motor_cmd[i]
            mc.mode, mc.q, mc.dq, mc.tau, mc.kp, mc.kd, mc.reserve = (
                c["mode"], c["q"], c["dq"], c["tau"], c["kp"], c["kd"], c["reserve"])
        m.reserve = list(msg["reserve"])
        m.crc = msg["crc"]
        if not self._pub.Write(m):
            raise RuntimeError(f"{self.topic} 写入失败")
        with self._lock:
            self.last_msg = msg
            self.count += 1

    def last_weight(self) -> float:
        with self._lock:
            return self.last_msg["mode_pr"] / 100.0 if self.last_msg else 0.0

    def stop(self) -> None:
        if self._pub is not None:
            self._pub.Close()
            self._pub = None
