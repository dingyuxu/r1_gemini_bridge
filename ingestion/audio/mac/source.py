"""
Mac 麦克风 → 16 kHz int16 PCM 块 的异步数据源。

    PortAudio 实时线程                     asyncio 主线程
    ─────────────────                     ──────────────
    每 CHUNK_MS 回调一次 _on_audio          async for chunk in src.chunks():
      float32 → int16 → bytes                 ... 发给 Gemini
      call_soon_threadsafe → queue ──────────▶

只负责"采集并交给主线程"，不碰 Gemini session、不做半双工判断——那些是上层编排的事。

用法:
    src = MacMicSource(asyncio.get_running_loop())
    src.start()
    async for pcm in src.chunks():
        await session.send_realtime_input(audio=types.Blob(data=pcm, mime_type=src.mime_type))
    src.stop()
"""
from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator, Optional

import numpy as np
import sounddevice as sd

from . import config

log = logging.getLogger("mic.mac")


class MacMicSource:
    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        device: Optional[int] = config.DEVICE_INDEX,
        sample_rate: int = config.SAMPLE_RATE,
        chunk_ms: int = config.CHUNK_MS,
        queue_max: int = config.QUEUE_MAX_CHUNKS,
    ):
        self._loop = loop
        self._device = device
        self._rate = sample_rate
        self._blocksize = sample_rate * chunk_ms // 1000   # 每块采样点数
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=queue_max)
        self._stream: Optional[sd.InputStream] = None
        self._dropped = 0

    # ---- 对外属性 ----
    @property
    def mime_type(self) -> str:
        return f"audio/pcm;rate={self._rate}"

    @property
    def dropped_chunks(self) -> int:
        """因主线程来不及消费而被丢弃的块数（诊断用）。"""
        return self._dropped

    # ---- 生命周期 ----
    def start(self) -> None:
        self._stream = sd.InputStream(
            samplerate=self._rate,
            channels=1,
            dtype="float32",
            blocksize=self._blocksize,
            device=self._device,
            callback=self._on_audio,
        )
        self._stream.start()
        log.info("Mac mic started (device=%s, %d Hz, %d ms/chunk)",
                 self._device if self._device is not None else "default",
                 self._rate, self._blocksize * 1000 // self._rate)

    def stop(self) -> None:
        if self._stream:
            self._stream.stop()
            self._stream.close()
            self._stream = None
        if self._dropped:
            log.warning("Mac mic: %d chunks dropped (main loop was busy)", self._dropped)

    # ---- 消费端 ----
    async def chunks(self) -> AsyncIterator[bytes]:
        """逐块产出 int16 LE 单声道 PCM；队列空时挂起，不阻塞事件循环。"""
        while True:
            yield await self._queue.get()

    # ---- PortAudio 回调（在 PortAudio 自己的实时线程里执行，必须快、不能阻塞）----
    def _on_audio(self, indata, frames, time_info, status) -> None:
        if status:
            log.debug("mic status: %s", status)
        pcm = (indata[:, 0] * 32767).astype(np.int16).tobytes()
        try:
            # asyncio.Queue 不是线程安全的；把 put 排到主线程的事件循环里执行
            self._loop.call_soon_threadsafe(self._queue.put_nowait, pcm)
        except asyncio.QueueFull:
            self._dropped += 1
