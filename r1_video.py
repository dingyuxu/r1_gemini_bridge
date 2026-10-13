"""
R1 前置相机适配：通过 videohub 服务 (VideoClient.GetImageSample) 轮询抓帧。

实测 R1 返回 1280x720 JPEG，约 350 KB，单次 RPC ~40 ms。
给 Gemini Live 用不需要这么大，这里缩到 width 宽、重新编码后缓存最新一帧，
接口与 sensors.Camera 一致：start() / stop() / latest_jpeg()。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

import cv2
import numpy as np

log = logging.getLogger("r1video")


class R1Camera:
    def __init__(self, iface: str, fps: float = 2.0, width: int = 640, quality: int = 70):
        self.iface = iface
        self.interval = 1.0 / max(fps, 0.1)
        self.width = width
        self.quality = quality
        self._frame: Optional[bytes] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.go2.video.video_client import VideoClient

        ChannelFactoryInitialize(0, self.iface)  # 单例，重复调用无副作用
        vc = VideoClient()
        vc.SetTimeout(2.0)
        vc.Init()
        log.info("R1 camera ready on %s (%.1f fps)", self.iface, 1 / self.interval)
        fails = 0
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                code, data = vc.GetImageSample()
                if code == 0 and data:
                    raw = bytes(data)
                    if not raw.endswith(b"\xff\xd9"):   # R1 偶尔吐出被截断的 JPEG，直接丢弃
                        fails += 1
                        continue
                    jpg = self._shrink(raw)
                    if jpg:
                        with self._lock:
                            self._frame = jpg
                    fails = 0
                else:
                    fails += 1
            except Exception as e:  # noqa: BLE001
                fails += 1
                if fails in (1, 10, 100):
                    log.warning("GetImageSample 失败 x%d: %s", fails, e)
            time.sleep(max(0.0, self.interval - (time.monotonic() - t0)))

    def _shrink(self, jpg: bytes) -> Optional[bytes]:
        img = cv2.imdecode(np.frombuffer(jpg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return None
        h, w = img.shape[:2]
        if w > self.width:
            img = cv2.resize(img, (self.width, int(h * self.width / w)), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, self.quality])
        return buf.tobytes() if ok else None

    def stop(self) -> None:
        self._stop.set()

    def latest_jpeg(self) -> Optional[bytes]:
        with self._lock:
            return self._frame
