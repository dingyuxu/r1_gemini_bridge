"""
R1 固件 ASR 文字 → Gemini Live 的推送循环（消费者）。

    R1AsrSource.results()  ──▶  半双工门控  ──▶  session.send_client_content(text, turn_complete=True)

与 ingestion.audio.mac.pump 的区别：这里送的是整句文字而不是音频流，所以
Gemini 服务端的 VAD / 打断检测对它不起作用，"要不要丢、要不要打断"必须在本地决定：

    is_muted()     为 True  → 这句直接丢弃（半双工：Gemini 正在播，听到的多半是它自己）
    is_speaking()  为 True  → 先调 on_interrupt() 停掉播放，再把这句发出去（全双工下的插话）

"Gemini 此刻是否在说话"这个状态属于上层（由扬声器侧维护），这里不持有它，只通过回调询问。

用法:
    src = R1AsrSource(loop, iface); src.start()
    asyncio.create_task(pump_asr_text_to_gemini(src, session, is_muted=..., is_speaking=..., on_interrupt=...))
"""
from __future__ import annotations

import logging
from typing import Callable, Optional

from google.genai import types

from .source import R1AsrSource

log = logging.getLogger("mic.r1.dds")


async def pump_asr_text_to_gemini(
    src: R1AsrSource,
    session,
    is_muted: Callable[[], bool] = lambda: False,
    is_speaking: Callable[[], bool] = lambda: False,
    on_interrupt: Optional[Callable[[], None]] = None,
) -> None:
    """持续把 ASR 句子作为用户轮次发给 Gemini，直到任务被取消。"""
    print("\n🎤 (对着机器人说话)", flush=True)
    async for r in src.results():
        if is_muted():
            log.info("🔇 忽略(Gemini 说话中): %r", r.text)
            continue
        if is_speaking() and on_interrupt:
            on_interrupt()
        print(f"\n🎤 你(机器人ASR, conf={r.confidence:.2f}, angle={r.angle:.0f}°): {r.text}", flush=True)
        await session.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=r.text)]),
            turn_complete=True,
        )
