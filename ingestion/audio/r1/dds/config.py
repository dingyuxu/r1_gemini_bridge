"""
R1 固件 ASR（DDS 话题 rt/audio_msg）输入参数。
"""
from __future__ import annotations

# 固件 ASR 结果发布的 DDS 话题（std_msgs/String，内容是 JSON）
TOPIC = "rt/audio_msg"

# 置信度阈值，低于它的句子丢弃。实测 R1 固件 confidence 恒为 0.5，
# 所以默认 0.0 等于不过滤；.env 里 ASR_MIN_CONF 可覆盖
MIN_CONFIDENCE = 0.0

# 文本最少字符数（去首尾空白后），不足则视为空
MIN_CHARS = 1

# 噪音过滤：一句话至少要含这么多个汉字，或者含一个 >=2 字母的英文单词，否则丢弃。
# 用来挡掉固件在安静环境下吐出的 ' 그 이 우리.' / '光闭强。' / '。' 之类幻觉
MIN_HAN = 2

# DDS 订阅者的接收队列深度（条）
DDS_QUEUE_DEPTH = 10
