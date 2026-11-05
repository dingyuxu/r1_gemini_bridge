"""
R1 固件 ASR 文字 → AsrResult 的异步数据源（订阅 DDS 话题 rt/audio_msg）。

机器人不会把原始麦克风音频发到网络上，但 voice 服务会把识别出的文字发布到
rt/audio_msg (std_msgs/String，内容是 JSON)：

    {"index": 4, "timestamp": 1791872042279, "type": 0, "text": "你好",
     "angle": 0, "speaker_id": 0, "emotion": "<|EMO_UNKNOWN|>",
     "confidence": 0.9, "language": "<|zh|>", "is_final": true}

实测 R1 固件: 每条消息就是一整句话，is_final 恒为 False，confidence 恒为 0.5。
所以这里不等 final，按 index 去重，并用"必须含中文或英文单词"过滤掉噪音
（例如 ' 그 이 우리.' / '光闭强。' / '。'）。

    CycloneDDS 回调线程                       asyncio 主线程
    ─────────────────                        ──────────────
    每条消息回调一次 _on_msg                  async for r in src.results():
      json → AsrResult → 去重/过滤               ... 发给 Gemini
      call_soon_threadsafe → queue ──────────▶

只负责"订阅、清洗并交给主线程"，不碰 Gemini session、不做半双工判断——那些是上层编排的事。

用法:
    src = R1AsrSource(asyncio.get_running_loop(), iface="en7")
    src.start()
    async for r in src.results():
        await session.send_client_content(turns=..., turn_complete=True)
    src.stop()
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from typing import AsyncIterator

from . import config

log = logging.getLogger("mic.r1.dds")

_PUNCT_ONLY = re.compile(r"^[\s\W_]*$")
_HAN = re.compile(r"[\u4e00-\u9fff]")          # 中文
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")       # 英文单词


@dataclass
class AsrResult:
    text: str
    confidence: float
    language: str
    angle: float
    index: int
    is_final: bool


class R1AsrSource:
    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        iface: str,
        topic: str = config.TOPIC,
        min_confidence: float = config.MIN_CONFIDENCE,
        min_chars: int = config.MIN_CHARS,
        min_han: int = config.MIN_HAN,
    ):
        self._loop = loop
        self._iface = iface
        self._topic = topic
        self._min_confidence = min_confidence
        self._min_chars = min_chars
        self._min_han = min_han
        self._queue: asyncio.Queue[AsrResult] = asyncio.Queue()
        self._last_index = -1
        self._sub = None

    # ---- 生命周期 ----
    def start(self) -> None:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
        from unitree_sdk2py.idl.std_msgs.msg.dds_ import String_

        ChannelFactoryInitialize(0, self._iface)  # 单例，重复调用无副作用
        self._sub = ChannelSubscriber(self._topic, String_)
        self._sub.Init(self._on_msg, config.DDS_QUEUE_DEPTH)
        log.info("R1 ASR subscriber ready on %s (%s)", self._iface, self._topic)

    def stop(self) -> None:
        if self._sub:
            self._sub.Close()
            self._sub = None

    # ---- 消费端 ----
    async def results(self) -> AsyncIterator[AsrResult]:
        """逐句产出通过过滤的识别结果；队列空时挂起，不阻塞事件循环。"""
        while True:
            yield await self._queue.get()

    # ---- DDS 回调（在 CycloneDDS 自己的线程里执行）----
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
        if len(r.text) < self._min_chars or _PUNCT_ONLY.match(r.text):
            log.debug("skip empty: %r", r.text)
            return
        han = len(_HAN.findall(r.text))
        if han < self._min_han and not _LATIN_WORD.search(r.text):
            log.info("🗑  忽略噪音: %r", r.text)
            return
        if r.confidence < self._min_confidence:
            log.info("skip low-confidence (%.2f): %r", r.confidence, r.text)
            return
        # asyncio.Queue 不是线程安全的；把 put 排到主线程的事件循环里执行
        self._loop.call_soon_threadsafe(self._queue.put_nowait, r)
