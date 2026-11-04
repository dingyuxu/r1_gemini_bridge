"""
Gemini Live → 本地 的接收循环（输出侧生产者），与具体设备无关。

    session.receive()  ──▶  分拣每条服务端消息:
                              音频块 (24 kHz int16 PCM)  → spk_q
                              interrupted                → spk_q.put(None) 哨兵 + on_interrupted()
                              输入/输出转写、搜索来源     → 打印到终端
                              turn_complete              → on_turn_complete()

只负责"收和分拣"，不播放、不持有半双工状态；扬声器侧消费 spk_q，
设备特定的收尾（如 R1 扬声器 flush）通过回调注入。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Optional

log = logging.getLogger("llm.recv")


async def receive_from_gemini(
    session,
    spk_q: asyncio.Queue,
    *,
    on_interrupted: Optional[Callable[[], None]] = None,
    on_turn_complete: Optional[Callable[[], Awaitable[None]]] = None,
) -> None:
    """
    持续接收 Gemini 消息直到任务被取消。

    spk_q:            元素为 bytes（音频块）或 None（打断哨兵：消费者应清空积压）
    on_interrupted:   服务端报告用户插话时调用（同步），用于清零半双工时间戳等
    on_turn_complete: 一轮回复结束时调用（异步），用于设备侧 flush 等
    """
    # SDK 的 session.receive() 在每个 turn_complete 后结束迭代，必须外层循环重新进入，
    # 否则只能收到第一轮回复。
    while True:
        async for msg in session.receive():
            sc = msg.server_content
            if not sc:
                continue

            if sc.interrupted:
                log.info("⏹  你打断了它")
                spk_q.put_nowait(None)
                if on_interrupted:
                    on_interrupted()
                continue

            if sc.input_transcription and sc.input_transcription.text:
                print(f"\n🎤 你: {sc.input_transcription.text}", flush=True)
            if sc.output_transcription and sc.output_transcription.text:
                print(f"🤖 Gemini: {sc.output_transcription.text}", end="", flush=True)

            if sc.model_turn and sc.model_turn.parts:
                for p in sc.model_turn.parts:
                    if p.inline_data and p.inline_data.data:
                        spk_q.put_nowait(p.inline_data.data)

            gm = getattr(sc, "grounding_metadata", None)
            if gm and gm.grounding_chunks:
                srcs = [c.web.title for c in gm.grounding_chunks if c.web and c.web.title]
                if srcs:
                    print(f"\n🔎 来源: {', '.join(dict.fromkeys(srcs))}", flush=True)

            if sc.turn_complete:
                print(flush=True)
                if on_turn_complete:
                    await on_turn_complete()
