"""R1 固件 ASR 文字输入（DDS rt/audio_msg）：R1AsrSource 订阅（生产者），pump_asr_text_to_gemini 推送（消费者）。"""
from .pump import pump_asr_text_to_gemini
from .source import AsrResult, R1AsrSource

__all__ = ["AsrResult", "R1AsrSource", "pump_asr_text_to_gemini"]
