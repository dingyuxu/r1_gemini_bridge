"""手势输入（石头剪刀布用）：摄像头的一帧 JPEG → 石头 / 剪刀 / 布。本机 MediaPipe 识别，不经过 Gemini。"""
from .recognizer import PAPER, ROCK, SCISSORS, GestureRecognizer, HandObservation, classify

__all__ = ["PAPER", "ROCK", "SCISSORS", "GestureRecognizer", "HandObservation", "classify"]
