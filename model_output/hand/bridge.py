#!/usr/bin/env python3
"""
灵巧手桥接：在机器人的机载电脑上跑的小服务，把 TCP 上收到的指令写给接在那台电脑串口上的 Revo 2 灵巧手。
单文件，只用 Python 标准库 + bc-stark-sdk，不依赖本仓库其它代码，拷过去就能跑。

什么时候用：灵巧手的线接在机器人的机载电脑上、那台电脑上**没有**跑宇树官方的 brainco_hand_service。
（跑着官方服务的话不要用这个——两个程序不能同时开同一个串口；那种情况在 .env 里设 REVO2_DDS=left|right，见 config.py）

    开发电脑（robot_view / rps_game.py / 检查脚本，.env 里 REVO2_HOST=<机载电脑 IP>:8015）
        ── TCP 长连接，一行一条 JSON ──▶ 机载电脑上的本脚本 ── bc-stark-sdk ──▶ 串口 ──▶ Revo 2 灵巧手

    请求                                                    回答
    {"cmd": "info"}                                         {"ok": true, "info": "设备信息"}
    {"cmd": "show", "positions": [6 个 0～1000], "speed": 1～1000}   {"ok": true}        只发指令，不等到位
    {"cmd": "positions"}                                    {"ok": true, "positions": [6 个实际位置]}
    {"cmd": "keep"}                                         {"ok": true}        手保持现在的姿势（见下面"安全"）
    出错                                                    {"ok": false, "error": "原因"}

在机载电脑上（要求：Python ≥ 3.9、glibc ≥ 2.31——bc-stark-sdk 的 Linux 安装包的要求；系统自带的是 Python 3.8 的话装不上）:
    sudo apt install -y libusb-1.0-0 libudev1          # 官方文档给的系统依赖，装一次
    pip3 install bc-stark-sdk                          # 装一次
    python3 revo2_bridge.py                            # 自动找串口；指定串口加 --serial /dev/ttyUSB0
    串口没权限：sudo usermod -aG dialout $USER 后重新登录

安全:
    - 启动时只连接灵巧手、把位置单位设成归一化（0～1000），不让手动
    - 客户端发过运动指令之后断开（程序退出 / 崩溃 / 断线被系统发现）：手慢速张开，不会一直攥着。只读过信息的连接断开时不动
    - Ctrl-C / SIGTERM 退出：先慢速张开（速度 190，读实际位置等到位，最多 6 秒），再断开串口
    - 例外：客户端发过 keep（hand_pose.py，比如关机前要手攥着）之后，上面两种情况都不张开，手留在那个姿势上，
      直到有新的运动指令
    - 没有鉴权，默认监听所有网卡的 8015 端口：只在机器人自己的网线 / 可信的局域网里用
还没有在真的机载电脑和真手上跑过（只用假的 SDK 测过逻辑）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import time

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("revo2.bridge")

PARK_POS = [0, 0, 0, 0, 0, 0]   # 停放 = 张开
SAFE_SPEED = 190                # 停放用的速度：每个关节不超过 0.5 rad/s（同 config.SAFE_SPEED）
TOLERANCE = 30                  # 每根手指离目标不到这么多算到位
PARK_TIMEOUT_S = 6.0            # 等张开到位最多等这么久


class LocalRevo2:
    """接在本机串口上的灵巧手（只用 bc-stark-sdk）。"""

    def __init__(self, serial_port: str = "") -> None:
        self.serial_port = serial_port
        self._sdk = None
        self._ctx = None
        self._slave_id = 0
        self.info = ""

    async def open(self) -> str:
        from bc_stark_sdk import main_mod as sdk

        devices = await sdk.auto_detect(False, self.serial_port or None, None)
        if not devices:
            where = self.serial_port or "本机所有串口 / CAN 适配器"
            raise RuntimeError(f"没找到 Revo 2 灵巧手（找过：{where}）。检查：通电了吗、线接好了吗、串口有权限吗（dialout 组）、"
                               "是不是别的程序（比如宇树的 brainco_hand_server）占着这个串口；口不对用 --serial 指定")
        dev = devices[0]
        ctx = await sdk.init_from_detected(dev)
        if await ctx.get_finger_unit_mode(dev.slave_id) != sdk.FingerUnitMode.Normalized:
            await ctx.set_finger_unit_mode(dev.slave_id, sdk.FingerUnitMode.Normalized)
        self._sdk, self._ctx, self._slave_id = sdk, ctx, dev.slave_id
        self.info = (f"{dev.hardware_type}，{dev.protocol_type}，端口 {dev.port_name}，从站号 0x{dev.slave_id:02X}，"
                     f"序列号 {dev.serial_number or '?'}，固件 {dev.firmware_version or '?'}")
        return self.info

    async def set_positions(self, positions: list, speed: int) -> None:
        await self._ctx.set_finger_positions_and_speeds(self._slave_id, positions, [speed] * 6)

    async def positions(self) -> list:
        return list((await self._ctx.get_motor_status(self._slave_id)).positions)

    async def park(self) -> bool:
        """慢速张开，读实际位置等到位；到位返回 True，超时返回 False。"""
        await self.set_positions(PARK_POS, SAFE_SPEED)
        deadline = time.monotonic() + PARK_TIMEOUT_S
        while True:
            if all(abs(p - t) <= TOLERANCE for p, t in zip(await self.positions(), PARK_POS)):
                return True
            if time.monotonic() > deadline:
                return False
            await asyncio.sleep(0.05)

    async def close(self) -> None:
        if self._ctx is not None:
            ctx, self._ctx = self._ctx, None
            await self._sdk.close_device_handler(ctx)


class BridgeServer:
    """一行一条 JSON 的 TCP 服务。对灵巧手串口的访问排队进行，一次一条。"""

    def __init__(self, hand: LocalRevo2) -> None:
        self.hand = hand
        self.closing = False            # 服务正在退出（退出流程自己会停放，断开的连接不用再管）
        self.keep = False               # 客户端要求手保持现在的姿势：断开 / 退出时都不张开，直到下一条运动指令
        self._lock = asyncio.Lock()

    async def handle_request(self, req: dict) -> dict:
        cmd = req.get("cmd")
        async with self._lock:
            if cmd == "info":
                return {"ok": True, "info": self.hand.info}
            if cmd == "show":
                pos, speed = req.get("positions"), req.get("speed", 1000)
                if not (isinstance(pos, list) and len(pos) == 6
                        and all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 1000 for v in pos)):
                    return {"ok": False, "error": "positions 要是 6 个 0～1000 的整数"}
                if not (isinstance(speed, int) and not isinstance(speed, bool) and 1 <= speed <= 1000):
                    return {"ok": False, "error": f"speed 要是 1～1000 的整数（收到 {speed!r}）"}
                await self.hand.set_positions(pos, speed)
                self.keep = False
                return {"ok": True}
            if cmd == "positions":
                return {"ok": True, "positions": await self.hand.positions()}
            if cmd == "keep":
                self.keep = True
                return {"ok": True}
            return {"ok": False, "error": f"不认识的命令：{cmd!r}"}

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        log.info("客户端连上了：%s", peer)
        moved = False                   # 这个连接发过运动指令没有
        cancelled = False               # 服务在退出（退出流程自己会停放，这里不用管）
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                try:
                    req = json.loads(raw.decode("utf-8"))
                    resp = await self.handle_request(req)
                    moved = moved or (req.get("cmd") == "show" and resp.get("ok", False))
                except Exception as e:  # noqa: BLE001  一条请求出错不影响连接
                    resp = {"ok": False, "error": f"{type(e).__name__}: {e}"}
                writer.write((json.dumps(resp, ensure_ascii=False) + "\n").encode("utf-8"))
                await writer.drain()
        except asyncio.CancelledError:
            cancelled = True
            raise
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()
            log.info("客户端断开了：%s", peer)
            if moved and not cancelled and not self.closing and not self.keep:
                # 控制这只手的程序走了（正常退出的话它自己已经张开过了；崩溃 / 断线的话手可能还攥着）：慢速张开
                log.info("⏹  客户端走了：手慢速张开")
                try:
                    async with self._lock:
                        await self.hand.set_positions(PARK_POS, SAFE_SPEED)
                except Exception as e:  # noqa: BLE001
                    log.warning("⚠️  张开失败：%s", e)


async def serve(host: str, port: int, serial_port: str) -> None:
    hand = LocalRevo2(serial_port)
    log.info("🖐  连接本机的 Revo 2 灵巧手（%s）…", serial_port or "自动找串口")
    log.info("✅ 连上了：%s", await hand.open())

    bridge = BridgeServer(hand)
    server = await asyncio.start_server(bridge.handle_client, host, port)    # 返回时已经在监听
    log.info("🌐 在 %s:%d 等开发电脑连过来（那边 .env 里设 REVO2_HOST=<本机 IP>:%d）。Ctrl-C 退出", host, port, port)
    try:
        # 不用 server.serve_forever()：被取消时它会等所有客户端断开（Python 3.12 起），那样下面的停放就排在客户端后面了
        await asyncio.Event().wait()
    finally:
        bridge.closing = True
        try:
            if bridge.keep:
                log.info("⏹  停下：客户端要求手保持现在的姿势，不张开，直接断开串口")
            else:
                log.info("⏹  停下：手慢速张开，到位后断开串口（最多等 %.0f 秒）…", PARK_TIMEOUT_S)
                if not await hand.park():
                    log.warning("⚠️  %.0f 秒内手没有张开到位（被挡住了？）", PARK_TIMEOUT_S)
        finally:
            await hand.close()
            server.close()


def _interrupt(signum, frame) -> None:
    raise KeyboardInterrupt


def main() -> None:
    parser = argparse.ArgumentParser(description="机载电脑上的 Revo 2 灵巧手 TCP 桥接")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址（默认 0.0.0.0 = 所有网卡）")
    parser.add_argument("--port", type=int, default=8015, help="TCP 端口（默认 8015）")
    parser.add_argument("--serial", default="", help="灵巧手的串口（如 /dev/ttyUSB0）；不给 = 自动找")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, _interrupt)   # 被 kill 和 Ctrl-C 走同一条路：先张开再退出
    try:
        asyncio.run(serve(args.host, args.port, args.serial))
    except KeyboardInterrupt:
        print("\n👋 bye")
    except RuntimeError as e:
        raise SystemExit(f"❌ {e}") from None


if __name__ == "__main__":
    main()
