"""
手势识别（石头剪刀布用）：一帧 JPEG → 石头 / 剪刀 / 布。在本机算，不经过 Gemini。

    JPEG ──解码、裁到 ROI──▶ MediaPipe HandLandmarker（一只手的 21 个关键点）──▶ classify() 数手指 ──▶ HandObservation

classify() 的规则（只看食指、中指、无名指、小指；不看拇指，握拳和出剪刀时每个人拇指的摆法都不一样）:
    四指都弯曲                          → rock（石头）
    四指都伸直                          → paper（布）
    食指、中指伸直，无名指、小指弯曲       → scissors（剪刀）
    其它（只伸一根食指、手正张开到一半……）  → None
一根手指算不算伸直：指尖到手腕的距离 ÷ PIP 关节到手腕的距离 > config.EXTENDED_RATIO（手指弯起来，指尖就比 PIP 关节离手腕近）。
两个距离量的是同一只手，所以手离相机远近、在画面里转成什么角度都不影响。

HandLandmarker 用 VIDEO 模式：上一帧找到手之后，下一帧只在那只手附近跟踪，不重新在整幅画面里找，所以快——
本机（Apple 芯片的 Mac）实测（640 像素宽，含 JPEG 解码）：手不动、跟住之后一帧约 3 ms；画面里没有手、全图找手时 5～6 ms；
手在动的合成画面里平均 6～8 ms。一次只认一只手（num_hands=1）。

模型文件第一次用时自动下载（config.MODEL_PATH / MODEL_URL）。mediapipe 的安装方式见 requirements.txt（要加 --no-deps）。
"""
from __future__ import annotations

import logging
import math
import ssl
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

import cv2
import numpy as np

from . import config

log = logging.getLogger("gesture")

ROCK, PAPER, SCISSORS = "rock", "paper", "scissors"

# MediaPipe 手部关键点的编号：0 = 手腕，9 = 中指根；每根手指 4 个点，从指根到指尖
WRIST, MIDDLE_ROOT = 0, 9
FINGERS = ((6, 8), (10, 12), (14, 16), (18, 20))   # 食指、中指、无名指、小指 各自的（PIP 关节，指尖）

# （食指，中指，无名指，小指）伸直没伸直 → 手势；表里没有的组合都不算
_GESTURES = {
    (False, False, False, False): ROCK,
    (True, True, True, True): PAPER,
    (True, True, False, False): SCISSORS,
}


@dataclass(frozen=True)
class HandObservation:
    """一帧里看到的一只手。"""
    gesture: Optional[str]   # rock / paper / scissors；看到手、但不是这三种手势 = None
    x: float                 # 手腕在画面（裁过 ROI 之后）里的位置，像素
    y: float
    size: float              # 手掌长度（手腕到中指根），像素。用来把"手移动了多少像素"换成"几个手掌长度"
    # 21 个关键点在原图里的归一化位置 (0..1, 0..1)，只用来在网页预览里画骨架；离线测试里可以不填
    landmarks: tuple[tuple[float, float], ...] = ()


def classify(points: Sequence[Sequence[float]]) -> Optional[str]:
    """21 个关键点 (x, y, z)（三个方向同一尺度）→ rock / paper / scissors；都不是返回 None。"""
    wrist = points[WRIST]
    extended = tuple(
        math.dist(points[tip], wrist) > config.EXTENDED_RATIO * math.dist(points[pip], wrist)
        for pip, tip in FINGERS
    )
    return _GESTURES.get(extended)


def ensure_model(path: Path = config.MODEL_PATH, url: str = config.MODEL_URL) -> None:
    """模型文件不在就下载（约 8 MB）。"""
    if path.exists():
        return
    import certifi

    log.info("⬇️  下载手部关键点模型（约 8 MB）→ %s", path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    try:
        # python.org 版 Python 默认找不到根证书，指定 certifi 的（同 gemini_client.py）
        ctx = ssl.create_default_context(cafile=certifi.where())
        with urllib.request.urlopen(url, timeout=30, context=ctx) as resp:
            part.write_bytes(resp.read())
        part.replace(path)
    except OSError as e:
        raise SystemExit(f"手部关键点模型下载失败（{e}）。请手动下载\n  {url}\n放到\n  {path}") from None


class GestureRecognizer:
    """
    用法:
        rec = GestureRecognizer()
        obs = rec.recognize(cam.latest_jpeg())   # 没看到手 → None；看到 → HandObservation
        rec.close()
    每帧调一次、按时间顺序调（VIDEO 模式靠上一帧的结果跟踪）。
    """

    def __init__(self, model_path: Path = config.MODEL_PATH, roi: tuple[float, float, float, float] = config.ROI):
        # 放在这里导入：mediapipe 只有石头剪刀布用，import 约 1 s
        import mediapipe as mp

        ensure_model(model_path)
        self._mp = mp
        self.roi = roi
        self._ts = 0
        vision = mp.tasks.vision
        self._landmarker = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=str(model_path)),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=1,
            min_hand_detection_confidence=config.MIN_CONFIDENCE,
            min_hand_presence_confidence=config.MIN_CONFIDENCE,
            min_tracking_confidence=config.MIN_CONFIDENCE,
        ))

    def recognize(self, jpeg: bytes) -> Optional[HandObservation]:
        frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return None
        h, w = frame.shape[:2]
        x0, y0, x1, y1 = self.roi
        rgb = cv2.cvtColor(frame[int(y0 * h):int(y1 * h), int(x0 * w):int(x1 * w)], cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]
        # VIDEO 模式要求时间戳（毫秒）严格递增
        self._ts = max(self._ts + 1, int(time.monotonic() * 1000))
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        result = self._landmarker.detect_for_video(image, self._ts)
        if not result.hand_landmarks:
            return None
        # 关键点是归一化坐标（x、z 按画面宽，y 按画面高），换成像素后三个方向尺度一致，才能比距离
        raw = result.hand_landmarks[0]
        points = [(p.x * w, p.y * h, p.z * w) for p in raw]
        landmarks = tuple((x0 + p.x * (x1 - x0), y0 + p.y * (y1 - y0)) for p in raw)
        wrist, root = points[WRIST], points[MIDDLE_ROOT]
        return HandObservation(classify(points), wrist[0], wrist[1], math.dist(wrist[:2], root[:2]), landmarks)

    def close(self) -> None:
        self._landmarker.close()
