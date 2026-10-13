"""
R1 音频输出适配：把 Gemini 的 24 kHz 语音流推到机器人扬声器。

R1 的 voice 服务 API ID 与 G1 完全一致 (TTS=1001, PLAY=1003, STOP=1004, LED=1010)，
Python SDK 目前只有 g1 的 AudioClient，直接复用。

PlayStream 要求: 16 kHz / 16-bit / 单声道 PCM，分块发送。
"""
from __future__ import annotations

import logging
import time

import numpy as np

log = logging.getLogger("r1audio")

R1_RATE = 16000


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
