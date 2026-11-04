"""
Mac 扬声器输出参数。
"""
from __future__ import annotations

# 必须等于 Gemini Live 返回语音的采样率（24 kHz），否则声音会变调；Mac 声卡直接按这个速率播，无需重采样
SAMPLE_RATE = 24000

# 用哪个输出设备。None = 系统默认（系统设置 → 声音 → 输出）；固定某个设备时填索引（`python -m sounddevice` 查看）
DEVICE_INDEX: int | None = None
