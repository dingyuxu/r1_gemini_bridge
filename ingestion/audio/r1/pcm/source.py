"""
R1 麦克风（UDP 组播）→ 16 kHz int16 PCM 块 的异步数据源。

机器人麦克风处于"唤醒模式"时，固件把降噪后的音频以 UDP 组播发到 239.168.123.161:5555，
单通道 / 16 kHz / 16-bit —— 正好是 Gemini Live 的输入格式，收到什么就发什么，不转码。

    asyncio 主线程（全部在事件循环内，不需要跨线程）
    ───────────────────────────────────────────
    loop.add_reader(sock) → 可读时 _on_readable()：
      recv 一个 UDP 包 → put_nowait(queue)          async for chunk in src.chunks():
                                                       ... 发给 Gemini

与 MacMicSource 接口一致（start / stop / chunks / mime_type），所以共用 ingestion.audio.pump_pcm_to_gemini。

用法:
    src = R1MicSource(asyncio.get_running_loop())
    src.start()
    async for pcm in src.chunks():
        await session.send_realtime_input(audio=types.Blob(data=pcm, mime_type=src.mime_type))
    src.stop()
"""
from __future__ import annotations

import asyncio
import logging
import socket
from typing import AsyncIterator, Optional

from . import config

log = logging.getLogger("mic.r1.pcm")


def find_local_ip(prefix: str = config.ROBOT_SUBNET_PREFIX) -> str:
    """
    找到本机连机器人那块网卡的 IPv4（加入组播时要用它指明收包网卡）。

    不依赖第三方库：开一个 UDP socket "connect" 到机器人网段的任意地址（不会真的发包），
    内核会按路由表选出口网卡，getsockname() 就是该网卡的 IP。再用前缀校验一下。
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect((prefix + "1", 9))
        ip = probe.getsockname()[0]
    except OSError as e:
        raise RuntimeError(f"找不到通往 {prefix}0/24 的网卡：{e}。请确认网线已连、网卡已拿到 {prefix}x 地址") from e
    finally:
        probe.close()
    if not ip.startswith(prefix):
        raise RuntimeError(f"通往机器人网段的出口 IP 是 {ip}，不在 {prefix}0/24 内；检查网卡配置/路由")
    return ip


class R1MicSource:
    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        local_ip: Optional[str] = None,
        group_ip: str = config.GROUP_IP,
        port: int = config.PORT,
        queue_max: int = config.QUEUE_MAX_PACKETS,
    ):
        self._loop = loop
        self._local_ip = local_ip
        self._group_ip = group_ip
        self._port = port
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=queue_max)
        self._sock: Optional[socket.socket] = None
        self._packets = 0
        self._bytes = 0
        self._dropped = 0
        self._watchdog: Optional[asyncio.TimerHandle] = None

    # ---- 对外属性 ----
    @property
    def mime_type(self) -> str:
        return config.MIME_TYPE

    @property
    def packets(self) -> int:
        return self._packets

    @property
    def dropped_chunks(self) -> int:
        """因发送侧来不及消费而被丢弃的包数（诊断用）。"""
        return self._dropped

    # ---- 生命周期 ----
    def start(self) -> None:
        local_ip = self._local_ip or find_local_ip()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):   # macOS 上多进程同收一个组播端口需要它
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", self._port))
        # IP_ADD_MEMBERSHIP: struct ip_mreq { 组地址, 本机网卡地址 }
        mreq = socket.inet_aton(self._group_ip) + socket.inet_aton(local_ip)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sock.setblocking(False)
        self._sock = sock
        self._loop.add_reader(sock.fileno(), self._on_readable)
        self._watchdog = self._loop.call_later(config.NO_DATA_WARN_S, self._warn_if_silent)
        log.info("R1 mic (multicast %s:%d via %s) started, %d Hz", self._group_ip, self._port, local_ip, config.SAMPLE_RATE)

    def stop(self) -> None:
        if self._watchdog:
            self._watchdog.cancel()
            self._watchdog = None
        if self._sock:
            self._loop.remove_reader(self._sock.fileno())
            try:
                mreq = socket.inet_aton(self._group_ip) + socket.inet_aton(self._local_ip or find_local_ip())
                self._sock.setsockopt(socket.IPPROTO_IP, socket.IP_DROP_MEMBERSHIP, mreq)
            except OSError:
                pass
            self._sock.close()
            self._sock = None
        if self._dropped:
            log.warning("R1 mic: %d packets dropped (sender was busy)", self._dropped)
        log.info("R1 mic stopped (%d packets, %.1f s audio)", self._packets, self._bytes / 2 / config.SAMPLE_RATE)

    # ---- 消费端 ----
    async def chunks(self) -> AsyncIterator[bytes]:
        """逐包产出 int16 LE 单声道 PCM；队列空时挂起，不阻塞事件循环。"""
        while True:
            yield await self._queue.get()

    # ---- 事件循环回调 ----
    def _on_readable(self) -> None:
        # 一次可读事件里把能收的都收掉，避免积压
        while True:
            try:
                data, _ = self._sock.recvfrom(config.RECV_BUF_BYTES)
            except BlockingIOError:
                return
            except OSError as e:
                log.warning("R1 mic recv error: %s", e)
                return
            if not data:
                continue
            if self._packets == 0:
                log.info("🎤 R1 mic: first packet (%d bytes ≈ %.0f ms)", len(data), len(data) / 2 / config.SAMPLE_RATE * 1000)
            self._packets += 1
            self._bytes += len(data)
            try:
                self._queue.put_nowait(data)
            except asyncio.QueueFull:
                self._dropped += 1

    def _warn_if_silent(self) -> None:
        if self._packets == 0:
            log.warning("⚠️  %.0f s 内没收到 R1 麦克风组播数据。请确认：麦克风已用 APP/遥控器切到唤醒模式；"
                        "网线直连 %s 网段；防火墙放行 UDP %d", config.NO_DATA_WARN_S, config.ROBOT_SUBNET_PREFIX, self._port)
