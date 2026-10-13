"""
传感器采集：麦克风(16kHz 16bit mono PCM) 和 摄像头(JPEG)。
两者都在后台线程采集，通过 asyncio 安全地交给主循环。
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
from typing import Optional

import cv2
import numpy as np
import sounddevice as sd

log = logging.getLogger("sensors")

SAMPLE_RATE = 16000
CHUNK_MS = 100  # 每块 100ms
CHUNK_FRAMES = SAMPLE_RATE * CHUNK_MS // 1000


class Microphone:
    """把麦克风 PCM 块送进 asyncio.Queue。"""

    def __init__(self, loop: asyncio.AbstractEventLoop, device: Optional[int] = None):
        self.loop = loop
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=50)
        self.device = device
        self._stream: Optional[sd.InputStream] = None

    def _callback(self, indata, frames, time_info, status):  # noqa: D401
        if status:
            log.debug("mic status: %s", status)
        pcm = (indata[:, 0] * 32767).astype(np.int16).tobytes()
        try:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, pcm)
        except asyncio.QueueFull:
            pass  # 丢掉旧数据，保证实时

    def start(self):
        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=CHUNK_FRAMES,
            device=self.device,
            callback=self._callback,
        )
        self._stream.start()
        log.info("Microphone started (device=%s)", self.device)

    def stop(self):
        if self._stream:
            self._stream.stop()
            self._stream.close()

    async def chunks(self):
        while True:
            yield await self.queue.get()


class Camera:
    """后台线程持续抓帧，latest_jpeg() 随时返回最新一帧。"""

    def __init__(self, source: str | int = 0, width: int = 640, quality: int = 70):
        self.source = int(source) if str(source).isdigit() else source
        self.width = width
        self.quality = quality
        self._frame: Optional[bytes] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        log.info("Camera started (source=%s)", self.source)

    def _run(self):
        cap = cv2.VideoCapture(self.source)
        if not cap.isOpened():
            log.error("无法打开摄像头 %s", self.source)
            return
        while not self._stop.is_set():
            ok, frame = cap.read()
            if not ok:
                continue
            h, w = frame.shape[:2]
            if w > self.width:
                frame = cv2.resize(frame, (self.width, int(h * self.width / w)))
            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
            if ok:
                with self._lock:
                    self._frame = buf.tobytes()
        cap.release()

    def stop(self):
        self._stop.set()

    def latest_jpeg(self) -> Optional[bytes]:
        with self._lock:
            return self._frame


def mic_device_from_env() -> Optional[int]:
    v = os.getenv("MIC_DEVICE", "").strip()
    return int(v) if v else None
