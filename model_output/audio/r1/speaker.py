"""
R1 机器人扬声器输出：设备适配（R1Speaker）+ 播放循环（play_to_r1_speaker）。

    spk_q  ──▶  play_to_r1_speaker  ──▶  on_before_play(chunk)
                                    ──▶  R1Speaker.play (线程池)
                                           24 kHz → 16 kHz 重采样，攒满 0.5 s
                                    ──▶  AudioClient.PlayStream (DDS RPC)  ──▶  R1 voice 服务

R1 的 voice 服务 API ID 与 G1 完全一致 (TTS=1001, PLAY=1003, STOP=1004, LED=1010)，
Python SDK 目前只有 g1 的 AudioClient，直接复用。

PlayStream 要求: 16 kHz / 16-bit / 单声道 PCM，分块发送。

队列元素约定（由 model_output.receive_from_gemini 生产）:
    bytes     一块 24 kHz int16 单声道 PCM；R1Speaker 内部重采样到 16 kHz 并攒满 0.5 s 才发一次 RPC
    None      打断哨兵：丢弃队列积压，并让机器人停止播放（PlayStop）
    TURN_END  本轮结束：把 R1Speaker 里不足 0.5 s 的尾巴 flush 出去。
              它和音频块在同一队列里排队，一定在本轮最后一块 play 之后才执行。

与 Mac 不同，PlayStream 只是把数据推给机器人、不等播放完成，所以这里不会按实时速度被卡住；
真正的播放缓冲在机器人一侧，打断时必须显式 stop。

半双工记账通过 on_before_play 回调注入（同 Mac 扬声器）。
所有 R1Speaker 调用都是阻塞的 DDS RPC，放到线程池执行；且全部在播放循环内串行调用，不会并发访问其内部缓冲。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Callable, Optional

import numpy as np

from ...receiver import TURN_END

log = logging.getLogger("spk.r1")

R1_RATE = 16000


# ---------------------------------------------------------------------------
# 设备适配：PCM 重采样 + AudioClient 封装
# ---------------------------------------------------------------------------
def resample_24k_to_16k(pcm24: bytes) -> bytes:
    """24 kHz int16 -> 16 kHz int16（线性插值，足够语音用）。"""
    x = np.frombuffer(pcm24, dtype=np.int16).astype(np.float32)
    if x.size == 0:
        return b""
    n_out = int(round(x.size * R1_RATE / 24000))
    idx = np.linspace(0, x.size - 1, n_out)
    y = np.interp(idx, np.arange(x.size), x)
    return np.clip(y, -32768, 32767).astype(np.int16).tobytes()


class R1Speaker:
    """
    用法:
        spk = R1Speaker("en7"); spk.open()
        spk.play(pcm24k_bytes)   # 可多次调用，流式
        spk.stop()               # 打断
    """

    APP = "gemini_live"

    def __init__(self, iface: str, volume: int | None = None):
        # 依赖 unitree_sdk2py，放在这里导入：Mac 模式 import 本模块时不需要装 SDK
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize
        from unitree_sdk2py.g1.audio.g1_audio_client import AudioClient

        ChannelFactoryInitialize(0, iface)
        self.client = AudioClient()
        self.client.SetTimeout(5.0)
        self.client.Init()
        if volume is not None:
            self.client.SetVolume(int(volume))
        self.stream_id = str(int(time.time() * 1000))
        self._buf = bytearray()
        log.info("R1 AudioClient ready on %s", iface)

    # ---- 播放 ----
    def play(self, pcm24k: bytes, min_chunk_bytes: int = 16000) -> None:
        """累积到 >= min_chunk_bytes (0.5 s @16kHz) 再发，减少 RPC 次数。"""
        self._buf += resample_24k_to_16k(pcm24k)
        if len(self._buf) >= min_chunk_bytes:
            self._flush()

    def flush(self) -> None:
        if self._buf:
            self._flush()

    def _flush(self) -> None:
        data = bytes(self._buf)
        self._buf.clear()
        ret = self.client.PlayStream(self.APP, self.stream_id, data)
        code = ret[0] if isinstance(ret, tuple) else ret
        if code not in (0, None):
            log.warning("PlayStream code=%s", ret)

    def stop(self) -> None:
        self._buf.clear()
        self.client.PlayStop(self.APP)
        self.stream_id = str(int(time.time() * 1000))  # 新的流 id

    # ---- 其他 ----
    def tts(self, text: str, speaker_id: int = 0) -> None:
        self.client.TtsMaker(text, speaker_id)

    def led(self, r: int, g: int, b: int) -> None:
        self.client.LedControl(r, g, b)


# ---------------------------------------------------------------------------
# 播放循环：消费 spk_q
# ---------------------------------------------------------------------------
async def play_to_r1_speaker(
    spk_q: asyncio.Queue,
    iface: str,
    *,
    on_before_play: Optional[Callable[[bytes], None]] = None,
) -> None:
    """持续从 spk_q 取音频块推到 R1 扬声器，直到任务被取消。iface = 连接 R1 的网卡名。"""
    spk = await asyncio.to_thread(R1Speaker, iface)   # DDS 初始化 + AudioClient 握手，阻塞
    while True:
        data = await spk_q.get()
        if data is None:  # 打断：清空积压 + 让机器人停播（机器人侧还有已推过去的缓冲）
            while not spk_q.empty():
                spk_q.get_nowait()
            await asyncio.to_thread(spk.stop)
            continue
        if data is TURN_END:
            await asyncio.to_thread(spk.flush)
            continue
        if on_before_play:
            on_before_play(data)
        await asyncio.to_thread(spk.play, data)
