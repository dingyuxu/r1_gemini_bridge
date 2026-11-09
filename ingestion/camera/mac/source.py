"""
Mac 摄像头采集（DEVICE=mac 时使用）：后台线程持续抓帧并编码成 JPEG，latest_jpeg() 随时返回最新一帧。
接口与 ingestion.camera.r1.R1CameraSource 一致：start() / stop() / latest_jpeg()。

    Camera 后台线程                              asyncio 主线程
    ───────────────                              ──────────────
    cv2.VideoCapture.read()  (~摄像头帧率)
      缩到 WIDTH 宽 → JPEG(JPEG_QUALITY)
      加锁覆盖 self._frame  ─── 只保留最新一帧 ───▶  latest_jpeg()  (ingestion.camera.pump_video_to_gemini 按 VIDEO_FPS 定时取)

和麦克风不同，这里不用队列：画面过时就没有价值，排队只会让 Gemini 看到几秒前的旧画面。
"""
from __future__ import annotations

import logging
import threading
from typing import Optional

import cv2

from . import config

log = logging.getLogger("camera.mac")


class MacCameraSource:
    """后台线程持续抓帧，latest_jpeg() 随时返回最新一帧。"""

    def __init__(
        self,
        source: str | int = config.DEVICE_INDEX,
        width: int = config.WIDTH,
        quality: int = config.JPEG_QUALITY,
    ):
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
