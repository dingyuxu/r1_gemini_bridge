"""
Mac 摄像头采集（DEVICE=mac 时使用）：后台线程持续抓帧并编码成 JPEG，latest_jpeg() 随时返回最新一帧。
接口与 r1_video.R1Camera 一致：start() / stop() / latest_jpeg()。
"""
from __future__ import annotations

import logging
import threading
from typing import Optional

import cv2

log = logging.getLogger("sensors")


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
