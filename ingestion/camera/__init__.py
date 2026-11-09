"""摄像头输入源。各设备源（mac、r1）共用 pump_video_to_gemini 推送。"""
from .pump import CameraSource, pump_video_to_gemini

__all__ = ["CameraSource", "pump_video_to_gemini"]
