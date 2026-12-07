"""
BrainCo Revo 2 灵巧手：连接 + 摆手势。灵巧手接在哪就用哪种连法（.env 里选，说明在 config.py），对外接口一样：

    连法        灵巧手接在哪                                            .env                     这边用什么
    ─────────   ─────────────────────────────────────────────────────   ──────────────────────   ─────────────────────────
    本机串口    USB 转接器（RS485 / ZQWL CAN FD）直接插在这台电脑上      （都不设；REVO2_PORT 可选） 官方 Python SDK bc-stark-sdk
    DDS         机器人机载电脑，那边跑着宇树官方的 brainco_hand_service   REVO2_DDS=left|right      宇树 SDK，经机器人网线发 DDS
    TCP 桥接    机器人机载电脑，那边跑着本目录的 bridge.py               REVO2_HOST=<IP[:端口]>     标准库 socket

    Revo2Hand.open()                    连上，返回一行设备信息。只连接，不发任何运动指令
    Revo2Hand.show("rock")              按 config.POSES 下发 6 个手指的目标位置和速度（默认 config.SPEED，出拳用）
    Revo2Hand.show("ready", 190)        同上，指定速度（出拳以外的动作都用 config.SAFE_SPEED）
    Revo2Hand.set_positions([...], 190) 直接给 6 个手指的目标位置和速度
    Revo2Hand.positions()               读 6 个手指的当前实际位置
    Revo2Hand.park()                    停放：慢速张开并等到位。结束 / 出错 / 被中断时先调它，再 close()
    Revo2Hand.close()                   断开。close(keep_pose=True) = 手留在现在的姿势上（hand_pose.py 用）

灵巧手出厂默认：左手从站号 0x7E、右手 0x7F，RS485 波特率 460800。
SDK 文档：https://www.brainco-hz.com/docs/revolimb-hand/revo2/python_sdk.html

速度和安全（照实体机器人安全规则）:
  - 只有出拳用全速（config.SPEED）；其它动作用 config.SAFE_SPEED（每个关节 ≤ 0.5 rad/s）
  - 每个动作都是"目标位置 + 速度上限"交给灵巧手自己的控制器走，不是一步跳过去
  - show() 只发指令，不等手指到位；手指被挡住时靠灵巧手自己的堵转保护
  - 同一只手同一时间只让一个程序控制（本机串口本来就只能被一个程序打开）

注意（本机串口）:
  - macOS 上 SDK 的动态库写死了 Homebrew 的 libusb 路径，没装时 import 就失败：brew install libusb
  - macOS 上 pip 能装到的最新版是 2.0.5（2.0.6 起没有 macOS 安装包），Linux 上是 2.0.9；这里用到的 7 个接口两版签名一样。
    2.0.7 才修好"自动检测会漏掉某些 FTDI 多通道转接器"，所以 2.0.5 上找不到灵巧手时先试试指定 REVO2_PORT
  - "位置 + 速度"指令 SDK 只在 RS485 / CAN FD 上支持，CAN 2.0 不行
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Optional

from . import config

log = logging.getLogger("hand.revo2")


class Revo2Error(RuntimeError):
    """SDK 加载不了 / 找不到灵巧手 / 连不上 / 断了。消息是写给人看的。"""


# ---------------------------------------------------------------------------
# 三种连法。每种都是 open() / send(6 个位置, 速度) / positions() / close()
# ---------------------------------------------------------------------------
class _SerialLink:
    """灵巧手的 USB 转接器直接插在这台电脑上：官方 SDK bc-stark-sdk（auto_detect → init_from_detected → close_device_handler）。"""

    def __init__(self, port: str):
        self.port = port
        self._sdk = None
        self._ctx = None        # SDK 的 DeviceContext
        self._slave_id = 0

    async def open(self) -> str:
        try:
            # 放在这里导入：不连灵巧手、或者走 DDS / TCP 桥接时不需要装这个 SDK
            from bc_stark_sdk import main_mod as sdk
        except ImportError as e:
            raise Revo2Error(
                f"加载灵巧手 SDK（bc-stark-sdk）失败：{e}\n"
                "没装的话：.venv/bin/pip install -r requirements.txt；"
                "macOS 上报 Library not loaded …libusb… 的话：brew install libusb"
            ) from None
        where = self.port or "本机所有串口 / CAN 适配器"
        try:
            devices = await sdk.auto_detect(False, self.port or None, None)   # 找到第一只就停
            if not devices:
                raise Revo2Error(
                    f"没找到灵巧手（找过：{where}）。检查：通电了吗、USB 转接器插上了吗、"
                    "别的程序是不是占着这个串口；口不对就在 .env 里设 REVO2_PORT。"
                    "灵巧手接在机器人的机载电脑上的话，要在 .env 里设 REVO2_DDS 或 REVO2_HOST"
                )
            dev = devices[0]
            ctx = await sdk.init_from_detected(dev)
            # 位置单位用归一化（0～1000）。已经是就不写，免得每次启动都改一遍灵巧手里存的设置
            if await ctx.get_finger_unit_mode(dev.slave_id) != sdk.FingerUnitMode.Normalized:
                await ctx.set_finger_unit_mode(dev.slave_id, sdk.FingerUnitMode.Normalized)
        except Revo2Error:
            raise
        except Exception as e:  # noqa: BLE001  SDK 的报错类型不固定（多数是 RuntimeError），统一转成给人看的
            raise Revo2Error(f"连接灵巧手失败（{where}）：{e}") from None
        self._sdk, self._ctx, self._slave_id = sdk, ctx, dev.slave_id
        return (f"{dev.hardware_type}，{dev.protocol_type}，端口 {dev.port_name}，从站号 0x{dev.slave_id:02X}，"
                f"序列号 {dev.serial_number or '?'}，固件 {dev.firmware_version or '?'}")

    async def send(self, positions: list[int], speed: int) -> None:
        await self._ctx.set_finger_positions_and_speeds(self._slave_id, positions, [speed] * 6)

    async def positions(self) -> list[int]:
        return list((await self._ctx.get_motor_status(self._slave_id)).positions)

    async def close(self) -> None:
        if self._ctx is not None:
            ctx, self._ctx = self._ctx, None
            await self._sdk.close_device_handler(ctx)


class _DdsLink:
    """
    灵巧手接在机器人机载电脑上，那边跑着宇树官方的 brainco_hand_service（串口 → DDS，
    https://github.com/unitreerobotics/brainco_hand_service）。照它的 main.cpp：
        rt/brainco/<left|right>/cmd     unitree_go MotorCmds_，6 个手指（顺序同 config.POSES）：
                                        q = 位置 0～1（0 张开、1 弯曲），dq = 速度 0～1。服务按 uint16(q × 1000) 截断取整
        rt/brainco/<left|right>/state   unitree_go MotorStates_，100 Hz：q = 实际位置 0～1
    服务每 10 ms 把"最后收到的那条指令"写给灵巧手一次，所以一个动作发一条指令就够。这里每条再补发几次
    （防丢包、防刚建连时对方还没订阅上），然后就不发了：别的程序后发的指令照样生效，不会两边抢。
    服务自己没有超时保护：控制它的程序退出 / 断线后，手停在最后一条指令的位置上。
    """

    STATE_WAIT_S = 3.0             # 连接时等第一条状态，最多等这么久
    STALE_S = 1.0                  # 这么久没有新状态就算断了
    REPEATS, REPEAT_S = 5, 0.02    # 每条指令补发几次、间隔多久

    def __init__(self, side: str, iface: str, domain: int = 0):
        self.side, self.iface, self.domain = side, iface, domain
        self.base = f"rt/brainco/{side}"
        self._pub = None
        self._sub = None
        self._msg = None                                # 复用一个 MotorCmds_，每次覆盖 q / dq
        self._state: Optional[tuple[list[float], float]] = None   # (6 个 q, 收到的时刻)，DDS 回调线程写
        self._count = 0                                 # 收到的状态条数
        self._left = 0                                  # 当前这条指令还要补发几次
        self._task: Optional[asyncio.Task] = None

    def _on_state(self, msg) -> None:                   # DDS 回调线程
        self._state = ([s.q for s in msg.states[:6]], time.monotonic())
        self._count += 1

    async def open(self) -> str:
        try:
            from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelPublisher, ChannelSubscriber
            from unitree_sdk2py.idl.default import unitree_go_msg_dds__MotorCmd_
            from unitree_sdk2py.idl.unitree_go.msg.dds_ import MotorCmds_, MotorStates_
        except ImportError as e:
            raise Revo2Error(f"REVO2_DDS 要用宇树 SDK（unitree_sdk2py），加载失败：{e}。先跑 ./setup_sdk.sh") from None
        try:
            ChannelFactoryInitialize(self.domain, self.iface)   # 进程内单例，和相机 / rt/lowstate 共用
            self._sub = ChannelSubscriber(f"{self.base}/state", MotorStates_)
            self._sub.Init(self._on_state, 10)
            self._pub = ChannelPublisher(f"{self.base}/cmd", MotorCmds_)
            self._pub.Init()
        except Exception as e:  # noqa: BLE001
            await self.close()
            raise Revo2Error(f"DDS 起不来（网卡 {self.iface}）：{e}。网线 / 转接器插上了吗、.env 的 ROBOT_IFACE 对吗") from None
        self._msg = MotorCmds_([unitree_go_msg_dds__MotorCmd_() for _ in range(6)])
        deadline = time.monotonic() + self.STATE_WAIT_S
        while self._state is None:
            if time.monotonic() > deadline:
                await self.close()
                raise Revo2Error(
                    f"{self.STATE_WAIT_S:g} 秒没收到 {self.base}/state（网卡 {self.iface}）。检查：机载电脑上的 "
                    "brainco_hand_server 在跑吗、它找到这只手了吗（灵巧手通电、绿灯常亮）、"
                    f"装的是左手还是右手（现在 REVO2_DDS={self.side}）"
                )
            await asyncio.sleep(0.02)
        t0, n0 = time.monotonic(), self._count
        await asyncio.sleep(0.3)
        hz = (self._count - n0) / (time.monotonic() - t0)
        return f"宇树 brainco_hand_service（DDS {self.base}/cmd、state，网卡 {self.iface}），状态 {hz:.0f} Hz"

    async def send(self, positions: list[int], speed: int) -> None:
        # +0.5：服务那边是 float32 乘 1000 再截断，不加的话个别值会少 1（如 251 → 250）；加了以后 0～1000 全都原样还原
        for cmd, p in zip(self._msg.cmds, positions):
            cmd.q, cmd.dq = (p + 0.5) / 1000.0, (speed + 0.5) / 1000.0
        self._write()
        self._left = self.REPEATS
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._repeat())
        # DDS 发出去没有回执。服务在的话状态是 100 Hz 不断的；状态断了说明服务停了 / 网线断了，这条指令多半没到
        if time.monotonic() - self._state[1] > self.STALE_S:
            raise Revo2Error(f"指令发了，但 {self.base}/state 已经超过 {self.STALE_S:g} 秒没有新数据，手多半没收到："
                             "机载电脑上的 brainco_hand_server 还在跑吗、网线还连着吗")

    def _write(self) -> None:
        if not self._pub.Write(self._msg):
            raise Revo2Error(f"{self.base}/cmd 发布失败")

    async def _repeat(self) -> None:
        try:
            while self._left > 0:
                await asyncio.sleep(self.REPEAT_S)
                self._left -= 1
                self._write()
        except Revo2Error as e:
            log.warning("⚠️  %s", e)

    async def positions(self) -> list[int]:
        state = self._state
        if state is None or time.monotonic() - state[1] > self.STALE_S:
            raise Revo2Error(f"{self.base}/state 超过 {self.STALE_S:g} 秒没有新数据：机载电脑上的 brainco_hand_server "
                             "还在跑吗、网线还连着吗")
        return [int(round(q * 1000)) for q in state[0]]

    async def close(self) -> None:
        if self._task is not None and not self._task.done():
            await asyncio.wait({self._task}, timeout=0.5)       # 让最后一条指令补发完
            self._task.cancel()
        for channel in (self._pub, self._sub):
            if channel is not None:
                channel.Close()
        self._pub = self._sub = None


class _BridgeLink:
    """灵巧手接在机器人机载电脑上，那边跑着本目录的 bridge.py：TCP 长连接，一行一条 JSON。"""

    def __init__(self, host: str):
        self.host = host
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._lock = asyncio.Lock()     # 一问一答要成对：同时来两条请求时排队，不然回答会对错号

    async def _rpc(self, req: dict, timeout: float = 3.0) -> dict:
        if self._writer is None:
            raise Revo2Error(f"和机载电脑上的灵巧手桥接（{self.host}）的连接已经关了")
        try:
            async with self._lock:
                self._writer.write((json.dumps(req, ensure_ascii=False) + "\n").encode("utf-8"))
                await self._writer.drain()
                raw = await asyncio.wait_for(self._reader.readline(), timeout=timeout)
        except Exception as e:  # noqa: BLE001
            raise Revo2Error(f"和机载电脑上的灵巧手桥接（{self.host}）通信失败：{e!r}") from None
        if not raw:
            raise Revo2Error(f"机载电脑上的灵巧手桥接（{self.host}）断开了")
        resp = json.loads(raw.decode("utf-8"))
        if not resp.get("ok"):
            raise Revo2Error(f"机载电脑上的灵巧手桥接返回错误：{resp.get('error', resp)}")
        return resp

    async def open(self) -> str:
        ip, _, tcp_port = self.host.rpartition(":") if ":" in self.host else (self.host, "", str(config.DEFAULT_BRIDGE_PORT))
        if not tcp_port.isdigit():
            raise Revo2Error(f".env 里 REVO2_HOST 要写成 IP 或 IP:端口，当前 {self.host!r}")
        try:
            self._reader, self._writer = await asyncio.wait_for(asyncio.open_connection(ip, int(tcp_port)), timeout=3.0)
        except Exception as e:  # noqa: BLE001
            raise Revo2Error(f"连不上机载电脑上的灵巧手桥接（{ip}:{tcp_port}）：{e!r}。"
                             "检查：网线通了吗、机载电脑上 bridge.py 在跑吗") from None
        try:
            resp = await self._rpc({"cmd": "info"})
        except Revo2Error:
            await self.close()
            raise
        return f"经 TCP 桥接 {ip}:{tcp_port} → {resp['info']}"

    async def send(self, positions: list[int], speed: int) -> None:
        await self._rpc({"cmd": "show", "positions": positions, "speed": speed})

    async def positions(self) -> list[int]:
        return list((await self._rpc({"cmd": "positions"}))["positions"])

    async def keep(self) -> None:
        """告诉桥接：手保持现在的姿势，这个连接断开时、桥接自己退出时都不要把手张开（直到下一条运动指令）。"""
        await self._rpc({"cmd": "keep"})

    async def close(self) -> None:
        if self._writer is not None:
            writer, self._writer, self._reader = self._writer, None, None
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# 对外的类
# ---------------------------------------------------------------------------
class Revo2Hand:
    """
    用法:
        hand = Revo2Hand()                      # 连法按 .env（config.HOST / DDS / PORT）
        print(await hand.open())
        try:
            await hand.show("ready", config.SAFE_SPEED)
            await hand.show("scissors")
        finally:
            await hand.park()
            await hand.close()
    参数不给（None）= 用 config 里的；给了就按给的（"" = 不用这种连法），检查脚本靠这个指定连法。
    """

    def __init__(self, port: Optional[str] = None, speed: int = config.SPEED,
                 poses: Optional[dict[str, list[int]]] = None, host: Optional[str] = None,
                 dds: Optional[str] = None, iface: Optional[str] = None, dds_domain: int = 0):
        self.port = config.PORT if port is None else port
        self.host = config.HOST if host is None else host.strip()
        self.dds = config.DDS if dds is None else dds.strip().lower()
        self.iface = iface              # DDS 用哪块网卡；None = 连接时读 .env 的 ROBOT_IFACE
        self.dds_domain = dds_domain    # 真机是 0；检查脚本做回环测试时用别的
        self.speed = speed              # show() 不指定速度时用它（出拳的速度）
        self.poses = poses or config.POSES
        self._link = None

    def _iface(self) -> str:
        return self.iface or os.getenv("ROBOT_IFACE", "eth0")

    def where(self) -> str:
        """会用哪种连法（给人看的一句话）。"""
        if self.host:
            return f"TCP 桥接 {self.host}（机载电脑上的 bridge.py）"
        if self.dds:
            return f"DDS rt/brainco/{self.dds}（机载电脑上的宇树 brainco_hand_service，网卡 {self._iface()}）"
        return f"本机串口 {self.port}" if self.port else "本机，自动检测所有串口 / CAN 适配器"

    async def open(self) -> str:
        """连上灵巧手，返回一行设备信息。失败抛 Revo2Error。只连接，不发任何运动指令。"""
        if self.host:
            link = _BridgeLink(self.host)
        elif self.dds:
            link = _DdsLink(self.dds, self._iface(), self.dds_domain)
        else:
            link = _SerialLink(self.port)
        info = await link.open()
        self._link = link
        return info

    async def set_positions(self, positions: list[int], speed: Optional[int] = None) -> None:
        """
        下发 6 个手指的目标位置（0～1000）和速度（1～1000，不给 = self.speed）。
        只发指令，不等到位：灵巧手自己的控制器从当前位置按不超过这个速度走过去。
        """
        await self._link.send(list(positions), speed or self.speed)

    async def show(self, gesture: str, speed: Optional[int] = None) -> None:
        """摆出 gesture（config.POSES 的键）。speed 不给 = self.speed（出拳的速度）。"""
        await self.set_positions(self.poses[gesture], speed)

    async def positions(self) -> list[int]:
        """6 个手指的当前实际位置（0～1000），顺序同 config.POSES。"""
        return await self._link.positions()

    async def reached(self, gesture: str) -> bool:
        """每根手指离 gesture 的目标位置都不超过 config.TOLERANCE。"""
        return all(abs(p - t) <= config.TOLERANCE for p, t in zip(await self.positions(), self.poses[gesture]))

    async def park(self, timeout: float = config.PARK_TIMEOUT_S) -> bool:
        """
        停放：用 SAFE_SPEED 张开到 config.PARK，等手指到位（读实际位置）或超时再返回；到位返回 True。
        结束 / 出错 / 被中断时先调它，再 close()。
        """
        await self.show(config.PARK, config.SAFE_SPEED)
        deadline = time.monotonic() + timeout
        while not await self.reached(config.PARK):
            if time.monotonic() > deadline:
                return False
            await asyncio.sleep(0.05)
        return True

    async def close(self, keep_pose: bool = False) -> None:
        """
        断开。keep_pose=True：断开以后手要留在现在的姿势上（hand_pose.py 用，比如关机前攥着）。
        本机串口和 DDS 两种连法断开后手本来就不动；TCP 桥接默认会在客户端断开时把手张开，所以要先告诉它别动。
        """
        if self._link is not None:
            link, self._link = self._link, None
            try:
                if keep_pose and isinstance(link, _BridgeLink):
                    await link.keep()
            finally:
                await link.close()
