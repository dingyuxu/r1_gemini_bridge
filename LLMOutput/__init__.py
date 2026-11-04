"""输出层：接收 Gemini Live 的返回并交给各设备（Mac / R1）的扬声器等输出端。"""
from .receiver import receive_from_gemini

__all__ = ["receive_from_gemini"]
