"""
Gemini Live → 本地 的接收循环（输出侧生产者），与具体设备无关。

    session.receive()  ──▶  分拣每条服务端消息:
                              音频块 (24 kHz int16 PCM)  → spk_q
                              interrupted                → spk_q.put(None) 哨兵 + on_interrupted()
                              输入/输出转写、搜索来源     → 打印到终端
                              turn_complete              → spk_q.put(TURN_END) 标记
                              tool_call（函数调用）       → on_tool_call(tool_call)，放到后台任务里执行，
                                                           不阻塞接收（如 model_output/actions 调 robot_view 转头）

只输出文字的模型（LIVE_MODEL=er2）没有音频块，回答文字在输出转写里：给了 speak 回调时，每轮结束把这一轮的回答文字
交给它去合成语音（model_output/tts.py），音频和 TURN_END 由它放进 spk_q。

只负责"收和分拣"，不播放、不持有半双工状态，也不知道下游是什么设备。
所有给扬声器的信息（音频、打断、本轮结束）都按顺序放进 spk_q，由各设备的 speaker loop 自行处理。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable, Optional

log = logging.getLogger("llm.recv")

# spk_q 中的"本轮回复结束"标记。和音频块走同一个队列，所以一定排在本轮最后一块之后被消费。
# 有内部缓冲的输出端（如 R1 扬声器攒 0.5 s 才发）收到它时 flush；无缓冲的（Mac）直接忽略。
TURN_END = object()


def _log_task_error(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception():
        log.error("处理 tool call 出错：%r", task.exception())


async def receive_from_gemini(
    session,
    spk_q: asyncio.Queue,
    *,
    on_interrupted: Optional[Callable[[], None]] = None,
    on_tool_call: Optional[Callable[[object], Awaitable[None]]] = None,
    speak: Optional[Callable[[str], None]] = None,
    on_user_speech: Optional[Callable[[], None]] = None,
) -> None:
    """
    持续接收 Gemini 消息直到任务被取消。

    spk_q:          元素为 bytes（音频块）/ None（打断哨兵）/ TURN_END（本轮结束）
    on_interrupted: 服务端报告用户插话时调用（同步），用于清零半双工时间戳；与设备无关
    on_tool_call:   收到函数调用时调用（异步，后台执行），负责执行并 session.send_tool_response；None = 不处理
    speak:          只输出文字的模型用：每轮结束时用这一轮的回答文字调用它（同步，不阻塞），由它合成语音并在音频之后
                    放 TURN_END；None = 模型自己出音频
    on_user_speech: 收到用户说话的转写时调用（同步）；speak 那一路用它发现"用户在语音合成还在念的时候插话"
    """
    pending: set[asyncio.Task] = set()   # 持有后台任务的引用，避免被垃圾回收
    reply: list[str] = []                # 这一轮到目前为止的回答文字（只在给了 speak 时攒）
    # SDK 的 session.receive() 在每个 turn_complete 后结束迭代，必须外层循环重新进入，
    # 否则只能收到第一轮回复。
    while True:
        async for msg in session.receive():
            if msg.tool_call and on_tool_call:
                task = asyncio.create_task(on_tool_call(msg.tool_call))
                pending.add(task)
                task.add_done_callback(pending.discard)
                task.add_done_callback(_log_task_error)
            if msg.tool_call_cancellation:
                log.info("Gemini 取消了函数调用 %s（已发出的动作不会撤回，需要时在审核页面中止）",
                         msg.tool_call_cancellation.ids)
            sc = msg.server_content
            if not sc:
                continue

            if sc.interrupted:
                log.info("⏹  你打断了它")
                reply.clear()
                spk_q.put_nowait(None)
                if on_interrupted:
                    on_interrupted()
                continue

            if sc.input_transcription and sc.input_transcription.text:
                print(f"\n🎤 你: {sc.input_transcription.text}", flush=True)
                if on_user_speech:
                    on_user_speech()
            if sc.output_transcription and sc.output_transcription.text:
                print(f"🤖 Gemini: {sc.output_transcription.text}", end="", flush=True)
                if speak:
                    reply.append(sc.output_transcription.text)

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
                if speak and reply:
                    speak("".join(reply))        # 音频和 TURN_END 由语音合成那边放进 spk_q
                    reply.clear()
                else:
                    spk_q.put_nowait(TURN_END)
