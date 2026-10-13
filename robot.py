"""
机器人执行层：把 Gemini ER 2 的 tool_call 翻译成 Unitree R1 的 SDK 调用。

- ROBOT_MODE=sim  : 只打印，不连机器人（Mac 上调试）
- ROBOT_MODE=real : 通过 unitree_sdk2py 的 LocoClient 控制真机

安全约束：
- 速度被夹在安全范围内
- 每次 move 都带 duration，结束后自动 StopMove
- 任何未知工具/异常都返回 error 且触发 stop
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any

log = logging.getLogger("robot")

# ---- 安全限幅 -------------------------------------------------------------
MAX_VX = 0.5      # m/s 前后
MAX_VY = 0.3      # m/s 左右
MAX_VYAW = 0.8    # rad/s 转向
MAX_DURATION = 4  # s 单次 move 最长时长


def _clamp(v: float, lim: float) -> float:
    return max(-lim, min(lim, float(v)))


# ---- Gemini 侧看到的工具声明 ----------------------------------------------
# 物理动作必须是 BLOCKING：模型会等动作做完再决定下一步。
TOOL_DECLARATIONS = [
    {
        "function_declarations": [
            {
                "name": "move",
                "description": (
                    "Move the robot for a short duration then stop. "
                    "vx: forward(+)/backward(-) speed in m/s (max 0.5). "
                    "vy: left(+)/right(-) speed in m/s (max 0.3). "
                    "vyaw: turn left(+)/right(-) in rad/s (max 0.8). "
                    "duration: seconds, max 4. Call repeatedly for longer moves."
                ),
                "behavior": "BLOCKING",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "vx": {"type": "NUMBER"},
                        "vy": {"type": "NUMBER"},
                        "vyaw": {"type": "NUMBER"},
                        "duration": {"type": "NUMBER"},
                    },
                    "required": ["duration"],
                },
            },
            {
                "name": "stop",
                "description": "Immediately stop all robot motion. Use when unsure or when the user says stop.",
                "behavior": "BLOCKING",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "wave_hand",
                "description": "Wave a hand to greet someone.",
                "behavior": "BLOCKING",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "turn_around": {
                            "type": "BOOLEAN",
                            "description": "Turn around while waving. Default false.",
                        }
                    },
                },
            },
            {
                "name": "shake_hand",
                "description": "Extend arm to shake hands with a person in front.",
                "behavior": "BLOCKING",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "stand_up",
                "description": "Stand up into a stable standing pose.",
                "behavior": "BLOCKING",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "damp",
                "description": "Enter damping (relaxed) mode. Only when robot is safely supported or the user explicitly asks.",
                "behavior": "BLOCKING",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "say",
                "description": "Speak a short sentence to the user (text-to-speech). Use for confirmations and questions.",
                "behavior": "BLOCKING",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"text": {"type": "STRING"}},
                    "required": ["text"],
                },
            },
            {
                "name": "ack",
                "description": "No-op acknowledgement. Call when a heartbeat arrives and nothing needs to change.",
                "behavior": "BLOCKING",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
        ]
    }
]


class RobotBackend:
    """统一接口；sim/real 两种实现。"""

    def move(self, vx: float, vy: float, vyaw: float, duration: float) -> None: ...
    def stop(self) -> None: ...
    def wave_hand(self, turn_around: bool = False) -> None: ...
    def shake_hand(self) -> None: ...
    def stand_up(self) -> None: ...
    def damp(self) -> None: ...
    def say(self, text: str) -> None: ...


class SimBackend(RobotBackend):
    def move(self, vx, vy, vyaw, duration):
        log.info("[SIM] move vx=%.2f vy=%.2f vyaw=%.2f for %.1fs", vx, vy, vyaw, duration)
        time.sleep(min(duration, 1.0))  # 模拟耗时但别太久
        log.info("[SIM] stop")

    def stop(self):
        log.info("[SIM] stop")

    def wave_hand(self, turn_around=False):
        log.info("[SIM] wave_hand turn_around=%s", turn_around)

    def shake_hand(self):
        log.info("[SIM] shake_hand")

    def stand_up(self):
        log.info("[SIM] stand_up")

    def damp(self):
        log.info("[SIM] damp")

    def say(self, text):
        log.info("[SIM] say: %s", text)
        # Mac 上顺手用系统 TTS 读出来，方便调试
        if os.uname().sysname == "Darwin":
            os.system(f'say "{text}" &')


class UnitreeBackend(RobotBackend):
    """
    基于官方 unitree_sdk2_python 的 R1 高层接口 (unitree_sdk2py.r1.loco)。
    参考: example/r1/high_level/r1_loco_client_example.py

    R1 FSM 状态:  ZeroTorque=0  Damp=1  Stance=4  Start(运控)=811
                  Lie2StandUp=701  StandUp2Lie=702
    """

    def __init__(self, iface: str):
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.r1.loco.r1_loco_client import LocoClient

        ChannelFactoryInitialize(0, iface)
        self.loco = LocoClient()
        self.loco.SetTimeout(10.0)
        self.loco.Init()
        log.info("Unitree R1 LocoClient ready on %s", iface)

    def move(self, vx, vy, vyaw, duration):
        # R1 的 SetVelocity 原生支持 duration，到时自动停；再补一个 StopMove 保险
        self.loco.SetVelocity(vx, vy, vyaw, duration)
        time.sleep(duration)
        self.loco.StopMove()

    def stop(self):
        self.loco.StopMove()

    # ---- 状态 ----
    RUN_FSM = 811  # 运控模式；WaveHand/ShakeHand/Move 只有在此模式下才会真正执行

    def fsm_id(self) -> int | None:
        import json
        from unitree_sdk2py.r1.loco.r1_loco_api import ROBOT_API_ID_LOCO_GET_FSM_ID
        code, data = self.loco._Call(ROBOT_API_ID_LOCO_GET_FSM_ID, "{}")
        return json.loads(data).get("data") if code == 0 and data else None

    def require_run_mode(self) -> None:
        f = self.fsm_id()
        if f != self.RUN_FSM:
            raise RuntimeError(f"robot not in locomotion mode (fsm={f}, need {self.RUN_FSM}); "
                               "run: damp(1) -> stance(4) -> start(811) first")

    @staticmethod
    def _check(code, what: str) -> None:
        if code not in (0, None):
            raise RuntimeError(f"{what} failed, code={code}")

    def wave_hand(self, turn_around=False):
        self.require_run_mode()
        # SDK 的 WaveHand() 不返回码，直接调 SetTaskId(0/1) 才能拿到固件返回值
        self._check(self.loco.SetTaskId(1 if turn_around else 0), "WaveHand")
        time.sleep(3)

    def shake_hand(self):
        # 官方示例：ShakeHand 需要调两次（伸手 -> 收回），中间停 3 秒
        self.require_run_mode()
        self._check(self.loco.ShakeHand(), "ShakeHand")
        time.sleep(3)
        self._check(self.loco.ShakeHand(), "ShakeHand(retract)")

    def stand_up(self):
        # Stance = 平衡站立。进入运控(811)需要人工确认安全，不交给模型
        self.loco.Stance()
        time.sleep(2)

    def damp(self):
        self.loco.Damp()

    def say(self, text):
        # R1 扬声器 TTS 接口随固件变化，这里先留日志；可换成宇树 AudioClient
        log.info("[TTS] %s", text)


def make_backend() -> RobotBackend:
    mode = os.getenv("ROBOT_MODE", "sim").lower()
    if mode == "real":
        return UnitreeBackend(os.getenv("ROBOT_IFACE", "eth0"))
    log.warning("ROBOT_MODE=sim —— 不连接真机，只打印动作")
    return SimBackend()


class ToolExecutor:
    """Gemini tool_call -> backend 调用。"""

    def __init__(self, backend: RobotBackend):
        self.backend = backend

    def execute(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        args = args or {}
        try:
            if name == "move":
                vx = _clamp(args.get("vx", 0), MAX_VX)
                vy = _clamp(args.get("vy", 0), MAX_VY)
                vyaw = _clamp(args.get("vyaw", 0), MAX_VYAW)
                dur = max(0.1, min(float(args.get("duration", 1.0)), MAX_DURATION))
                self.backend.move(vx, vy, vyaw, dur)
                return {"status": "success", "moved": {"vx": vx, "vy": vy, "vyaw": vyaw, "duration": dur}}
            if name == "stop":
                self.backend.stop()
                return {"status": "success"}
            if name == "wave_hand":
                self.backend.wave_hand(bool(args.get("turn_around", False)))
                return {"status": "success"}
            if name == "shake_hand":
                self.backend.shake_hand()
                return {"status": "success"}
            if name == "stand_up":
                self.backend.stand_up()
                return {"status": "success"}
            if name == "damp":
                self.backend.damp()
                return {"status": "success"}
            if name == "say":
                self.backend.say(str(args.get("text", "")))
                return {"status": "success"}
            if name == "ack":
                return {"status": "ok"}
            return {"status": "error", "message": f"unknown tool {name}"}
        except Exception as e:  # noqa: BLE001
            log.exception("tool %s failed", name)
            try:
                self.backend.stop()
            finally:
                return {"status": "error", "message": str(e)}
