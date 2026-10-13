"""
R1 麦克风输入适配：订阅机器人内置 ASR 的识别结果 (DDS 话题 rt/audio_msg)。

机器人不会把原始麦克风音频发到网络上，但 voice 服务会把识别出的文字发布到
rt/audio_msg (std_msgs/String，内容是 JSON)：

    {"index": 4, "timestamp": 1791872042279, "type": 0, "text": "你好",
     "angle": 0, "speaker_id": 0, "emotion": "<|EMO_UNKNOWN|>",
     "confidence": 0.9, "language": "<|zh|>", "is_final": true}

实测 R1 固件: 每条消息就是一整句话，is_final 恒为 False，confidence 恒为 0.5。
所以这里不等 final，按 index 去重，并用"必须含中文或英文单词"过滤掉噪音
（例如 ' 그 이 우리.' / '光闭强。' / '。'）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass

log = logging.getLogger("r1asr")

TOPIC = "rt/audio_msg"
_PUNCT_ONLY = re.compile(r"^[\s\W_]*$")
_HAN = re.compile(r"[\u4e00-\u9fff]")          # 中文
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")       # 英文单词
_MIN_HAN = 2                                    # 至少 2 个汉字，挡掉 '光闭强。' 这类单字噪音需 >=2


@dataclass
class AsrResult:
    text: str
    confidence: float
    language: str
    angle: float
    index: int
    is_final: bool


class R1Asr:
    """
    用法:
        asr = R1Asr(loop, iface="en7")
        asr.start()
        text = await asr.queue.get()      # 只会拿到 is_final 且有效的句子
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, iface: str,
                 min_confidence: float = 0.0, min_chars: int = 1):
        self.loop = loop
        self.iface = iface
        self.min_confidence = min_confidence
        self.min_chars = min_chars
        self.queue: asyncio.Queue[AsrResult] = asyncio.Queue()
        self._last_index = -1
        self._sub = None

    def start(self) -> None:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
        from unitree_sdk2py.idl.std_msgs.msg.dds_ import String_

        ChannelFactoryInitialize(0, self.iface)  # 单例，重复调用无副作用
        self._sub = ChannelSubscriber(TOPIC, String_)
        self._sub.Init(self._on_msg, 10)
        log.info("R1 ASR subscriber ready on %s (%s)", self.iface, TOPIC)

    def stop(self) -> None:
        if self._sub:
            self._sub.Close()

    # ---- DDS 回调（在 DDS 线程里执行）----
    def _on_msg(self, msg) -> None:
        try:
            d = json.loads(msg.data)
        except Exception:
            log.debug("bad json: %r", msg.data[:80])
            return
        r = AsrResult(
            text=str(d.get("text", "")).strip(),
            confidence=float(d.get("confidence", 0.0)),
            language=str(d.get("language", "")),
            angle=float(d.get("angle", 0.0)),
            index=int(d.get("index", -1)),
            is_final=bool(d.get("is_final", False)),
        )
        if r.index == self._last_index:
            return  # 重复
        self._last_index = r.index
        if len(r.text) < self.min_chars or _PUNCT_ONLY.match(r.text):
            log.debug("skip empty: %r", r.text)
            return
        han = len(_HAN.findall(r.text))
        if han < _MIN_HAN and not _LATIN_WORD.search(r.text):
            log.info("🗑  忽略噪音: %r", r.text)
            return
        if r.confidence < self.min_confidence:
            log.info("skip low-confidence (%.2f): %r", r.confidence, r.text)
            return
        self.loop.call_soon_threadsafe(self.queue.put_nowait, r)
