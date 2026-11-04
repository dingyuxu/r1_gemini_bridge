"""
Mac 麦克风 → Gemini Live 的推送循环（消费者）。

    MacMicSource.chunks()  ──▶  半双工门控  ──▶  session.send_realtime_input(audio=…)

"Gemini 此刻是否在说话"这个状态属于上层（由扬声器侧维护），这里不持有它，
而是通过 `is_muted` 回调询问，保持本模块只依赖"采集 + 发送"两件事。

用法:
    mic = MacMicSource(loop); mic.start()
    asyncio.create_task(pump_to_gemini(mic, session, is_muted=lambda: ...))
"""
from __future__ import annotations

import logging
from typing import Callable

from google.genai import types

from .source import MacMicSource

log = logging.getLogger("mic.mac")


async def pump_to_gemini(
    mic: MacMicSource,
    session,
    is_muted: Callable[[], bool] = lambda: False,
) -> None:
    """
    持续把麦克风 PCM 块发给 Gemini，直到任务被取消。

    is_muted() 为 True 时发送等长静音帧而不是停发：保持音频流连续，
    服务端 VAD 不会因断流而丢失时间基准、吞掉你再次开口的前几百毫秒。
    """
    muted = False
    async for chunk in mic.chunks():
        now_muted = is_muted()
        if now_muted != muted:
            muted = now_muted
            print("\n🔇 (Gemini 在说话，麦克风已静音)" if muted else "\n🎤 (可以说话了)", flush=True)
        if muted:
            chunk = b"\x00" * len(chunk)
        await session.send_realtime_input(
            audio=types.Blob(data=chunk, mime_type=mic.mime_type)
        )
