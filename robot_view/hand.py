"""
robot_view 的灵巧手增量模块：给 R1 的 3D 视图（8010）多加一只 Revo 2 灵巧手（渲染状态 + 真机下发 + 可选摄像头小窗）。

    DEVICE=mac（仿真）  只维护灵巧手的目标位置 / 速度，随 WebSocket /ws 推给 8010 网页 3D 渲染
    DEVICE=r1 （真机）  启动时尝试连接 Revo 2（连不上不阻塞 robot_view 启动）；收到指令时同时下发给真手并同步 3D 渲染；
                        退出时先慢速张开（park）再断开

挂到 robot_view 现有 FastAPI 服务（默认 127.0.0.1:8010）上的接口：
    GET  /api/hand               当前灵巧手状态（手势、6 指目标、速度、是否连着真手、是否有摄像头流）
    POST /api/hand               设置手势或 6 指位置：{"gesture": "rock"|"paper"|"scissors"|"ready", "speed": 1000}
    POST /api/hand/frame         rps_game.py 推送最新一帧带骨架的 JPEG（仅内存缓存，用于 8010 右下角小窗显示）
    GET  /api/hand/camera.mjpeg  8010 网页右下角摄像头小窗的 MJPEG 流
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Optional

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import StreamingResponse

from model_output.hand import Revo2Error, Revo2Hand, config as hand_config

log = logging.getLogger("robot_view.hand")

CAMERA_STALE_S = 3.0   # 超过这么久没收到新帧，就认为摄像头推流停了，网页小窗自动收起


class HandController:
    """robot_view 持有的 Revo 2 灵巧手状态与真机下发器（跑在 uvicorn 的同一个 asyncio 循环里）。"""

    def __init__(self, *, real_hand: bool) -> None:
        self.real_hand = real_hand
        self._hand: Optional[Revo2Hand] = None
        self._gesture: Optional[str] = hand_config.PARK
        self._positions: list[int] = list(hand_config.POSES[hand_config.PARK])
        self._speed: int = hand_config.SAFE_SPEED
        self._human: Optional[str] = None
        self._latency_ms: Optional[float] = None
        self._frame: Optional[bytes] = None
        self._frame_ts: float = 0.0
        self._closing: bool = False

    @property
    def connected(self) -> bool:
        return self._hand is not None

    def set_frame(self, jpeg: bytes) -> None:
        self._frame = jpeg
        self._frame_ts = time.monotonic()

    def state(self) -> dict:
        has_cam = self._frame is not None and (time.monotonic() - self._frame_ts) < CAMERA_STALE_S
        return {
            "gesture": self._gesture,
            "positions": list(self._positions),
            "speed": self._speed,
            "connected": self.connected,
            "mode": "real" if self.real_hand else "sim",
            "human": self._human,
            "latency_ms": self._latency_ms,
            "camera": has_cam,
        }

    async def start(self) -> None:
        """uvicorn 启动时调用。DEVICE=r1 时尝试连接真手，连不上只打警告、不影响 robot_view 启动。只连接，不让手动。"""
        if not self.real_hand:
            log.info("🖐  灵巧手：仿真渲染模式（DEVICE=mac，不下发真手）")
            return
        hand = Revo2Hand()
        log.info("🖐  连接 Revo 2 灵巧手：%s", hand.where())
        try:
            info = await hand.open()
            actual = await hand.positions()
        except Revo2Error as e:
            await hand.close()
            log.warning("⚠️  没连上 Revo 2 灵巧手：%s", e)
            log.warning("⚠️  robot_view 照常启动，但只有 3D 画面里的手会动，真手不会动（连法在 .env：REVO2_DDS / REVO2_HOST / REVO2_PORT）")
            return
        self._hand = hand
        self._gesture, self._positions = None, actual      # 3D 画面先摆成真手现在的样子
        log.info("🖐  Revo 2 灵巧手已连接：%s；当前手指位置 %s", info, actual)

    async def stop(self) -> None:
        """uvicorn 退出时调用：结束 MJPEG 流；连着真手就先慢速张开（停放）再断开。"""
        self._closing = True
        if self._hand is None:
            return
        hand, self._hand = self._hand, None
        log.info("🖐  停放 Revo 2 灵巧手（慢速张开后断开）…")
        try:
            if not await hand.park():
                log.warning("⚠️  灵巧手 %.0f s 内未张开到位", hand_config.PARK_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001
            log.warning("⚠️  停放灵巧手失败：%s", e)
        finally:
            await hand.close()

    async def command(
        self,
        *,
        gesture: Optional[str] = None,
        positions: Optional[list[int]] = None,
        speed: Optional[int] = None,
        human: Optional[str] = None,
        latency_ms: Optional[float] = None,
    ) -> dict:
        if gesture is not None:
            if gesture not in hand_config.POSES:
                raise ValueError(f"未知手势 {gesture!r}，可选：{', '.join(hand_config.POSES)}")
            target = list(hand_config.POSES[gesture])
        elif positions is not None:
            if not (isinstance(positions, list) and len(positions) == 6
                    and all(type(v) is int and 0 <= v <= 1000 for v in positions)):
                raise ValueError("positions 必须是 6 个 0～1000 的整数")
            target = list(positions)
        else:
            raise ValueError("需要提供 gesture 或 positions")

        spd = hand_config.SPEED if speed is None else speed
        if not (type(spd) is int and 1 <= spd <= 1000):
            raise ValueError(f"speed 必须是 1～1000 的整数，收到 {spd!r}")

        # 先发给真手，发成功了再改 3D 画面的状态：发失败时（抛异常 → 接口返回 502）画面不会假装手动了
        if self._hand is not None:
            await self._hand.set_positions(target, spd)

        self._gesture = gesture
        self._positions = target
        self._speed = spd
        self._human = human
        self._latency_ms = round(latency_ms, 1) if latency_ms is not None else None
        return self.state()


def build_hand_router(hand: HandController) -> APIRouter:
    r = APIRouter()

    @r.get("/api/hand")
    def get_hand() -> dict:
        return hand.state()

    @r.post("/api/hand")
    async def set_hand(payload: dict = Body(...)) -> dict:
        try:
            return await hand.command(
                gesture=payload.get("gesture"),
                positions=payload.get("positions"),
                speed=payload.get("speed"),
                human=payload.get("human"),
                latency_ms=payload.get("latency_ms"),
            )
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"灵巧手下发失败：{e}") from None

    @r.post("/api/hand/frame")
    async def post_frame(request: Request) -> dict:
        data = await request.body()
        if data:
            hand.set_frame(data)
        return {"ok": True}

    @r.get("/api/hand/camera.mjpeg")
    async def camera_mjpeg(request: Request) -> StreamingResponse:
        async def gen():
            last = None
            while not hand._closing:
                if await request.is_disconnected():
                    break
                frame = hand._frame
                if frame is not None and frame is not last:
                    last = frame
                    yield b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n"
                await asyncio.sleep(0.05)

        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame")

    return r
