"""
Mac 麦克风采集参数。

这些值对齐 Gemini Live 的输入要求（16 kHz / 16-bit / 单声道 PCM），一般不需要改。
"""
from __future__ import annotations

# 采样率。直接等于 Gemini 要求的输入采样率，省掉重采样
SAMPLE_RATE = 16000

# 每块音频的时长。越小延迟越低、WebSocket 帧越多；50 ms 是常见折中
CHUNK_MS = 50

# 用哪个麦克风。None = 系统默认；多个麦克风时填索引（`python -m sounddevice` 查看列表）
DEVICE_INDEX: int | None = None

# 采集线程 → 主线程 的队列上限（块数）。100 × 50 ms = 5 s；主线程卡住超过这个时长就丢新数据保实时
QUEUE_MAX_CHUNKS = 100

# 发给 Gemini 时声明的 MIME 类型
MIME_TYPE = f"audio/pcm;rate={SAMPLE_RATE}"
