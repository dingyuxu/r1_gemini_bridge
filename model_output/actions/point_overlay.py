"""
调试：把模型调用 point_at 时给的画面位置标在当时那一帧上存下来，用来分清"指不准"是哪一步的问题。

    标记不在物体上                 → 模型给的 (x, y) 不准（换模型 / 改提示词 / 提高发给模型的画面分辨率）
    标记在物体上，手臂却指偏了      → 相机参数或距离不对（robot_view/motion/camera.py），或者手臂没转到位

存到 config.POINT_DUMP_DIR（.env 的 POINT_DUMP_DIR，默认 tmp/point_at，留空不存），文件名 = 时间_x_y.jpg。
画面左下角写着这次调用的参数和结果（只用英文字符：OpenCV 的 putText 画不了中文）。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

import cv2
import numpy as np


def save_point_overlay(jpeg: bytes, x: float, y: float, out_dir: str | Path, caption: str = "") -> Optional[Path]:
    """
    jpeg : 发给模型的那一帧
    x, y : 模型给的画面位置，各 0–1000（x 从左到右，y 从上到下）
    返回存下的文件路径；这一帧解不出来时返回 None。
    """
    img = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return None
    h, w = img.shape[:2]
    px = min(w - 1, max(0, round(x / 1000.0 * (w - 1))))
    py = min(h - 1, max(0, round(y / 1000.0 * (h - 1))))
    size = max(12, w // 40)
    gap = max(3, size // 4)
    # 先画白色粗线再画红色细线：深色、浅色背景上都看得清。十字中间留空，不挡住被指的那个点
    for color, thick in (((255, 255, 255), 5), ((0, 0, 255), 2)):
        cv2.circle(img, (px, py), size, color, thick, cv2.LINE_AA)
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            cv2.line(img, (px + dx * gap, py + dy * gap), (px + dx * size * 2, py + dy * size * 2), color, thick, cv2.LINE_AA)
    if caption:                              # 左下角：黑底白字
        scale = max(0.45, w / 1600.0)
        (tw, th), base = cv2.getTextSize(caption, cv2.FONT_HERSHEY_SIMPLEX, scale, 1)
        cv2.rectangle(img, (0, h - th - base - 10), (min(w, tw + 16), h), (0, 0, 0), -1)
        cv2.putText(img, caption, (8, h - base - 4), cv2.FONT_HERSHEY_SIMPLEX, scale, (255, 255, 255), 1, cv2.LINE_AA)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{datetime.now():%Y%m%d-%H%M%S}_x{x:.0f}_y{y:.0f}.jpg"
    if not cv2.imwrite(str(path), img):
        return None
    return path
