"""
R1 前置相机适配：通过 videohub 服务 (VideoClient.GetImageSample) 轮询抓帧。

实测 R1 返回 1280x720 JPEG，约 350 KB，单次 RPC ~40 ms。
给 Gemini Live 用不需要这么大，这里缩到 width 宽、重新编码后缓存最新一帧，
接口与 ingestion.camera.mac.MacCameraSource 一致：start() / stop() / latest_jpeg()。

    R1 videohub                         Mac: R1CameraSource 后台线程                 asyncio 主线程
    ───────────                         ────────────────────────────                 ──────────────
                ◀── GetImageSample() ── 每 1/capture_fps 秒一次（扣除本轮耗时）
    JPEG 1280x720 ───────────────────▶  SHRINK=True : 解码 → 缩到 WIDTH 宽 → JPEG(JPEG_QUALITY)
                                        SHRINK=False: 原图直接用（只检查 JPEG 首尾标记）
                                        加锁覆盖 self._frame ── 只保留最新一帧 ──▶  latest_jpeg()

R1 没有 Python 专用的视频客户端；其 videohub 接口与 Go2 一致，直接复用 go2 的 VideoClient。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

import cv2
import numpy as np

from . import config

log = logging.getLogger("camera.r1")


class R1CameraSource:
    def __init__(
        self,
        iface: str,
        capture_fps: float = config.CAPTURE_FPS,
        width: int = config.WIDTH,
        quality: int = config.JPEG_QUALITY,
        rpc_timeout: float = config.RPC_TIMEOUT_S,
        shrink: bool = config.SHRINK,
    ):
        self.iface = iface
        self.interval = 1.0 / max(capture_fps, 0.1)   # 下限 0.1 防止除零
        self.width = width
        self.quality = quality
        self.rpc_timeout = rpc_timeout
        self.shrink = shrink
        self._frame: Optional[bytes] = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        # 依赖 unitree_sdk2py，放在线程里导入：Mac 模式 import 本模块时不需要装 SDK，DDS 握手也不卡主线程
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.go2.video.video_client import VideoClient

        ChannelFactoryInitialize(0, self.iface)  # 单例，重复调用无副作用
        vc = VideoClient()
        vc.SetTimeout(self.rpc_timeout)
        vc.Init()
        log.info("R1 camera ready on %s (capture %.1f fps, %s)", self.iface, 1 / self.interval,
                 f"shrink to {self.width}px q{self.quality}" if self.shrink else "original JPEG")
        fails = 0
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                code, data = vc.GetImageSample()
                if code == 0 and data:
                    raw = bytes(data)
                    jpg = self._shrink(raw) if self.shrink else self._passthrough(raw)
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

    @staticmethod
    def _passthrough(jpg: bytes) -> Optional[bytes]:
        """不压缩时原样使用；不解码，只用 JPEG 起止标记(FFD8 / FFD9)挡掉明显不完整的帧。"""
        if jpg[:2] == b"\xff\xd8" and jpg[-2:] == b"\xff\xd9":
            return jpg
        log.debug("drop non-JPEG / truncated frame (%d bytes)", len(jpg))
        return None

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
