"""
手势识别参数（石头剪刀布用）。
"""
from __future__ import annotations

import os
from pathlib import Path

# MediaPipe 手部关键点模型（约 8 MB，Apache-2.0）。不放进仓库：第一次用时自动从 MODEL_URL 下载到 MODEL_PATH；
# 这台机器上不了网时，在别处下载好放到这个路径即可
MODEL_PATH = Path(__file__).resolve().parents[2] / "assets" / "mediapipe" / "hand_landmarker.task"
MODEL_URL = "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task"


def _roi() -> tuple[float, float, float, float]:
    raw = os.getenv("RPS_ROI", "").strip() or "0,0,1,1"
    try:
        x0, y0, x1, y1 = (float(v) for v in raw.split(","))
    except ValueError:
        raise SystemExit(f".env 里 RPS_ROI 要写成 x0,y0,x1,y1 四个数（如 0.25,0.1,0.75,0.8），当前 {raw!r}") from None
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise SystemExit(f".env 里 RPS_ROI 的四个数要在 0～1 之间，且 x0 < x1、y0 < y1，当前 {raw!r}")
    return x0, y0, x1, y1


# 只在画面的这一块里找手：.env 的 RPS_ROI=x0,y0,x1,y1（宽、高各按 0～1 算，左上角是 0,0），不设 = 整幅画面。
# R1 前置相机是 146° 广角：人的手在画面里很小，机器人自己抬起来的灵巧手也可能入镜、被当成人的手；
# 裁到人出拳的那一块，两个问题一起解决
ROI = _roi()

# 一根手指算不算伸直：指尖到手腕的距离 ÷ PIP 关节（从指根数第二个关节）到手腕的距离 > 这个值算伸直，否则算弯曲。
# 用 MediaPipe 自己的 11 张测试照片量过（14 只手、56 根手指）：弯曲的 0.55～0.86，伸直的 1.23～1.44，取中间
EXTENDED_RATIO = 1.05

# 找手 / 跟踪的置信度下限（MediaPipe 的默认值）
MIN_CONFIDENCE = 0.5
