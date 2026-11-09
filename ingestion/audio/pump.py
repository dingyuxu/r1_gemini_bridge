"""
任意 16 kHz PCM 源 → Gemini Live 的推送循环（消费者）。

    src.chunks()  ──▶  半双工门控  ──▶  session.send_realtime_input(audio=…)

对输入源只有两点要求（见 PcmSource 协议）：
    - async for chunk in src.chunks()   逐块产出 int16 LE 单声道 PCM
    - src.mime_type                     形如 "audio/pcm;rate=16000"
Mac 麦克风（ingestion.audio.mac）和 R1 组播麦克风（ingestion.audio.r1.pcm）都满足，共用这一个循环。

"Gemini 此刻是否在说话"这个状态属于上层（由扬声器侧维护），这里不持有它，
而是通过 `is_muted` 回调询问，保持本模块只依赖"采集 + 发送"两件事。

用法:
    mic = MacMicSource(loop); mic.start()
    asyncio.create_task(pump_pcm_to_gemini(mic, session, is_muted=lambda: ...))
"""
from __future__ import annotations

import logging
from typing import AsyncIterator, Callable, Protocol

from google.genai import types

log = logging.getLogger("mic.pump")


class PcmSource(Protocol):
    @property
    def mime_type(self) -> str: ...

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def chunks(self) -> AsyncIterator[bytes]: ...


async def pump_pcm_to_gemini(
    src: PcmSource,
    session,
    is_muted: Callable[[], bool] = lambda: False,
) -> None:
    """
    持续把 PCM 块发给 Gemini，直到任务被取消。

    is_muted() 为 True 时发送等长静音帧而不是停发：保持音频流连续，
    服务端 VAD 不会因断流而丢失时间基准、吞掉你再次开口的前几百毫秒。
    """
    muted = False
    async for chunk in src.chunks():
        now_muted = is_muted()
        if now_muted != muted:
            muted = now_muted
            print("\n🔇 (Gemini 在说话，麦克风已静音)" if muted else "\n🎤 (可以说话了)", flush=True)
        if muted:
            chunk = b"\x00" * len(chunk)
        await session.send_realtime_input(
            audio=types.Blob(data=chunk, mime_type=src.mime_type)
        )
