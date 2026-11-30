"""
Mac 摄像头采集参数。
"""
from __future__ import annotations

import os

# 用哪个摄像头：.env 的 MAC_CAMERA_INDEX。0 = 系统默认；接了多个摄像头（如自带 + 外接 Logitech）时填索引，
# 也可填 RTSP/GStreamer 地址。哪个索引是哪台，用 python -m checks.measure_camera_fov --list 看
DEVICE_INDEX: int | str = os.getenv("MAC_CAMERA_INDEX", "0").strip() or "0"

# 发给 Gemini 前把画面等比缩到这个宽度（像素）。640 足够看懂场景，体积约为 720p 的 1/4
WIDTH = 640

# JPEG 编码质量（0-100）。70 时一帧约 20~40 KB
JPEG_QUALITY = 70
