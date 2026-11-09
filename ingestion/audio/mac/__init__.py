"""Mac 麦克风输入：MacMicSource 采集（生产者）；推送用通用的 ingestion.audio.pump_pcm_to_gemini。"""
from .source import MacMicSource

__all__ = ["MacMicSource"]
