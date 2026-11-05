"""
Mac 摄像头采集参数。
"""
from __future__ import annotations

# 用哪个摄像头。0 = 系统默认；多个摄像头时填索引，也可填 RTSP/GStreamer 地址
DEVICE_INDEX: int | str = 0

# 发给 Gemini 前把画面等比缩到这个宽度（像素）。640 足够看懂场景，体积约为 720p 的 1/4
WIDTH = 640

# JPEG 编码质量（0-100）。70 时一帧约 20~40 KB
JPEG_QUALITY = 70
