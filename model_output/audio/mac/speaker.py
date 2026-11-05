"""
Gemini 音频块 → Mac 扬声器 的播放循环（输出侧消费者）。

    spk_q  ──▶  on_before_play(chunk)  ──▶  RawOutputStream.write (线程池)  ──▶  默认输出设备

队列元素约定（由 model_output.receive_from_gemini 生产）:
    bytes     一块 24 kHz int16 单声道 PCM
    None      打断哨兵：丢弃队列里尚未播放的积压
    TURN_END  本轮结束：Mac 声卡无应用层缓冲，无需 flush，忽略

out.write 会阻塞到声卡缓冲区有空位，等于按实时播放速度消费；积压留在 spk_q 里，
所以清空队列就能让打断生效。阻塞写放到线程池执行，避免卡住事件循环上的其他协程。

半双工记账（"Gemini 正在说话到什么时候"）属于上层编排，通过 on_before_play 回调注入，
在写声卡之前调用，保证声音出来之前麦克风侧已经静音。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

import sounddevice as sd

from ...receiver import TURN_END
from . import config

log = logging.getLogger("spk.mac")


async def play_to_mac_speaker(
    spk_q: asyncio.Queue,
    *,
    on_before_play: Optional[Callable[[bytes], None]] = None,
    sample_rate: int = config.SAMPLE_RATE,
    device: Optional[int] = config.DEVICE_INDEX,
) -> None:
    """持续从 spk_q 取音频块写到 Mac 扬声器，直到任务被取消。"""
    with sd.RawOutputStream(samplerate=sample_rate, channels=1, dtype="int16", device=device) as out:
        log.info("Mac speaker started (device=%s, %d Hz)",
                 device if device is not None else "default", sample_rate)
        while True:
            data = await spk_q.get()
            if data is None:  # 打断：清空积压（已写进声卡缓冲的几十毫秒无法撤回）
                while not spk_q.empty():
                    spk_q.get_nowait()
                continue
            if data is TURN_END:
                continue
            if on_before_play:
                on_before_play(data)
            await asyncio.to_thread(out.write, data)
