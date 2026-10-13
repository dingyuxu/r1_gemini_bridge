"""
voice_chat.py 用的"安全动作"工具集：只包含原地、不位移、不改变站立状态的动作。

  wave_hand / shake_hand  -> robot.py 的后端（ROBOT_MODE=sim 只打印，real 走 LocoClient）
  set_led                 -> R1 头部 RGB 灯（AudioClient.LedControl），完全无物理风险
  stop                    -> LocoClient.StopMove，任何时候都允许

刻意不暴露 move / stand_up / damp：语音误识别一句话就可能让机器人走动或软倒。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

log = logging.getLogger("safe_actions")

SAFE_TOOL_DECLARATIONS = [
    {
        "function_declarations": [
            {
                "name": "wave_hand",
                "description": "Wave one hand to greet or say goodbye. Robot stays in place. Takes ~3 s.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "turn_around": {
                            "type": "boolean",
                            "description": "True = wave while turning the torso toward the back. Default false.",
                        }
                    },
                },
            },
            {
                "name": "shake_hand",
                "description": "Extend the right hand forward to shake hands with the person in front, hold ~3 s, then retract. Robot stays in place.",
                "parameters": {"type": "object", "properties": {}},
            },
            {
                "name": "set_led",
                "description": "Set the color of the robot's head LED. Use for mood/feedback, e.g. green when happy, red when warning, off to turn off.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "color": {
                            "type": "string",
                            "enum": ["red", "green", "blue", "white", "yellow", "purple", "cyan", "orange", "off"],
                        }
                    },
                    "required": ["color"],
                },
            },
            {
                "name": "stop",
                "description": "Immediately stop any ongoing motion. Call when the user says stop/停/别动, or if anything seems wrong.",
                "parameters": {"type": "object", "properties": {}},
            },
        ]
    }
]

_COLORS = {
    "red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 0, 255), "white": (255, 255, 255),
    "yellow": (255, 200, 0), "purple": (160, 0, 255), "cyan": (0, 255, 255), "orange": (255, 90, 0),
    "off": (0, 0, 0),
}


class SafeActions:
    """
    backend : robot.RobotBackend（由 robot.make_backend() 创建，尊重 ROBOT_MODE）
    led_fn  : callable(r, g, b) 或 None（SPEAKER=r1 时用 R1Speaker.led）
    """

    def __init__(self, backend, led_fn=None):
        self.backend = backend
        self.led_fn = led_fn
        self._lock = threading.Lock()   # 同一时刻只执行一个动作
        self.busy_until = 0.0

    def execute(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        args = args or {}
        if name == "stop":                       # stop 不排队，立刻执行
            return self._run(lambda: self.backend.stop(), "stop")
        if not self._lock.acquire(blocking=False):
            return {"ok": False, "error": "another action is still running, try again in a few seconds"}
        try:
            if name == "wave_hand":
                return self._run(lambda: self.backend.wave_hand(bool(args.get("turn_around", False))), name, 3.5)
            if name == "shake_hand":
                return self._run(lambda: self.backend.shake_hand(), name, 7.0)
            if name == "set_led":
                color = str(args.get("color", "off")).lower()
                rgb = _COLORS.get(color)
                if rgb is None:
                    return {"ok": False, "error": f"unknown color {color}"}
                if self.led_fn is None:
                    log.info("[SIM] set_led %s %s", color, rgb)
                    return {"ok": True, "simulated": True, "color": color}
                return self._run(lambda: self.led_fn(*rgb), f"set_led {color}")
            return {"ok": False, "error": f"unknown or disallowed tool: {name}"}
        finally:
            self._lock.release()

    def _run(self, fn, label: str, est_sec: float = 0.0) -> dict[str, Any]:
        t0 = time.monotonic()
        self.busy_until = t0 + est_sec
        try:
            fn()
            log.info("✅ %s (%.1fs)", label, time.monotonic() - t0)
            return {"ok": True, "action": label}
        except Exception as e:  # noqa: BLE001
            log.error("❌ %s: %s", label, e)
            return {"ok": False, "error": str(e)}
