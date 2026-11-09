"""
R1 前置相机采集参数。
"""
from __future__ import annotations

# 向机器人要截图的频率（次/秒），决定缓存里的最新帧有多新（最多旧 1/CAPTURE_FPS 秒）。
# 与发给 Gemini 的频率（.env 的 VIDEO_FPS）是两回事：这里只管"多久截一次"，发送由 ingestion.camera.pump_video_to_gemini 控制。
CAPTURE_FPS = 1.0

# 是否在发给 Gemini 前压缩（缩小 + 重新编码 JPEG）。
#   True : 缩到 WIDTH 宽、按 JPEG_QUALITY 重新编码，一帧约几十 KB，小字/远处细节可能变糊
#   False: 直接发 R1 返回的原图（1280x720，约 350 KB），不解码不重编码；WIDTH / JPEG_QUALITY 不生效
SHRINK = False

# SHRINK=True 时把画面等比缩到这个宽度（像素）。R1 原图 1280x720 约 350 KB，缩到 640 宽后约几十 KB
WIDTH = 1280

# SHRINK=True 时重新编码 JPEG 的质量（0-100）
JPEG_QUALITY = 95

# 单次 GetImageSample RPC 的超时（秒）。实测单次约 40 ms
RPC_TIMEOUT_S = 2.0
