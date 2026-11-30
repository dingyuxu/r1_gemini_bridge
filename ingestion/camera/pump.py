"""
任意摄像头源 → Gemini Live 的视频推送循环（消费者），与具体设备无关。

    cam.latest_jpeg()  ──(每 1/fps 秒取一次)──▶  session.send_realtime_input(video=…)
                                            └─▶  （可选）同一份字节落盘到 dump_dir

对摄像头源只有一点要求（见 CameraSource 协议）：
    - cam.latest_jpeg()   返回最新一帧 JPEG bytes，还没有帧时返回 None
Mac 摄像头（ingestion.camera.mac）和 R1 前置相机（ingestion.camera.r1）都满足，共用这一个循环。

摄像头侧只缓存"最新一帧"而不是队列：画面过时就没有价值。这里按固定频率取，
若与上次取到的是同一个对象（采集侧还没产出新帧）就跳过，不重复发送。

用法:
    cam = MacCameraSource(); cam.start()
    asyncio.create_task(pump_video_to_gemini(cam, session, fps=1.0, dump_dir=None))
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Protocol

from google.genai import types

log = logging.getLogger("camera.pump")


class CameraSource(Protocol):
    def start(self) -> None: ...

    def stop(self) -> None: ...

    def latest_jpeg(self) -> Optional[bytes]: ...


async def pump_video_to_gemini(
    cam: CameraSource,
    session,
    fps: float = 1.0,
    dump_dir: str | Path | None = None,
    on_sent: Optional[Callable[[bytes], None]] = None,
) -> None:
    """
    按 fps 把最新一帧 JPEG 推给 Gemini，直到任务被取消；没有新帧就不发。

    dump_dir: 调试用。非空时把每一帧实际发出的 JPEG 另存到 <dump_dir>/<启动时间>/ 下。
    on_sent : 每发出一帧后调用（参数 = 刚发出的 JPEG），voice_chat 用它记住\"模型最后看到的那一帧\"（point_at 标点调试用）。
    """
    last = None
    sent = 0
    out_dir: Optional[Path] = None
    if dump_dir:
        out_dir = Path(dump_dir) / datetime.now().strftime("%Y%m%d-%H%M%S")
        out_dir.mkdir(parents=True, exist_ok=True)
        log.info("🗂  发送的视频帧将保存到 %s", out_dir.resolve())
    while True:
        await asyncio.sleep(1.0 / fps)
        frame = cam.latest_jpeg()
        if not frame or frame is last:
            continue
        last = frame
        await session.send_realtime_input(video=types.Blob(data=frame, mime_type="image/jpeg"))
        sent += 1
        if on_sent:
            on_sent(frame)
        if out_dir:
            # 保存的就是刚发出去的同一份字节；文件名 = 序号_时分秒.毫秒
            name = f"{sent:05d}_{datetime.now().strftime('%H%M%S.%f')[:-3]}.jpg"
            await asyncio.to_thread((out_dir / name).write_bytes, frame)
        if sent == 1:
            log.info("📷 视频流已开始 (%s, %.1f fps, %d KB/帧)", type(cam).__name__, fps, len(frame) // 1024)
