"""检查石头剪刀布（不开相机、不连灵巧手），五步：
  1) 数手指的规则（ingestion/gesture 的 classify）：用画出来的手骨架（21 个关键点）验证 石头 / 剪刀 / 布 / 其它；
     拇指怎么摆、手转什么角度、多大，结果都不变
  2) 出拳逻辑（rps_game.RpsGame）：按 30 fps 喂识别结果——晃拳头数拍子不出；剪刀 / 布第 CONFIRM_FRAMES 帧出；
     拳头停够 ROCK_STILL_S 才出布；一帧认错不理；人收手 HOLD_S 后回到预备姿势；人中途换手势跟着换；
     同一拳摆满 MAX_SHOW_S 先收回，人收手或换手势之后才再出；READY 改成 ROCK（平时握拳）时人出剪刀不用发指令
  3) 灵巧手驱动（model_output/hand 的 Revo2Hand）：SDK 换成假的，验证发出去的位置 = config.POSES、出拳用 SPEED、
     其它动作用 SAFE_SPEED（按文档的最大速度换算，每个关节不超过 0.5 rad/s）、停放（park）慢速张开并等到位、
     单位模式只在需要时才改、找不到灵巧手时报错、关闭时走 close_device_handler
  4) 主循环（rps_game.play）：假相机 + 假识别器 + 假灵巧手，验证同一帧不重复处理、手势变了才发指令、
     出拳全速、收回预备姿势慢速
  5) 识别器（GestureRecognizer）：真的加载 MediaPipe 模型（没下载过会先下载，约 8 MB），没有手的画面应返回 None，并打印一帧耗时
  6) robot_view 的灵巧手接口（/api/hand）：3D 状态、连着真手时指令原样下发、发失败不假装手动了、robot_view 读得到 .env 里的连法
  7) DDS 连法（REVO2_DDS）：本机回环上起一个假的宇树 brainco_hand_service，验证指令原样到达、读状态、停放、断流报错
  第 3 步里还有 TCP 桥接（REVO2_HOST）：本机回环上起真的 BridgeServer（下面的 SDK 是假的）
真的手认得准不准不在这里测（要对着相机试：rps_game.py --no-hand）；真的灵巧手用 checks/check_revo2_hand.py。
用法: .venv/bin/python -m checks.check_rps（在仓库根目录）
全部通过时最后一行是"✅ 全部通过"，退出码 0；否则对应那条打 ❌，退出码 1。
"""
import asyncio
import contextlib
import itertools
import logging
import math
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import cv2
import numpy as np

import rps_game
from ingestion.gesture import PAPER, ROCK, SCISSORS, GestureRecognizer, HandObservation, classify
from model_output.hand import Revo2Error, Revo2Hand, config as hand_config
from model_output.hand.revo2 import _DdsLink
from rps_game import CONFIRM_FRAMES, HOLD_S, MAX_SHOW_S, READY, ROCK_STILL_S, RpsGame

failed = 0
FPS = 30
# 灵巧手文档（modbus_foundation 的"手指最大/最小值设置"）里各电机的默认最大速度，°/s：拇指尖部、拇指根部、四指
DOC_MAX_SPEED_DEG_S = (145, 150, 130, 130, 130, 130)


def check(desc: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  {'✅' if ok else '❌'} {desc}" + (f"  —— {detail}" if detail else ""))


# ---------------------------------------------------------------------------
# 1) 数手指的规则
# ---------------------------------------------------------------------------
def skeleton(fingers: str, thumb_out: bool = False, turn_deg: float = 0.0, tilt_deg: float = 0.0, scale: float = 100.0):
    """
    画一只手的 21 个关键点（MediaPipe 的编号）。fingers：食指 / 中指 / 无名指 / 小指各一位，1 = 伸直，0 = 弯曲。
    手掌在 xy 平面、手指朝 +y；弯曲的手指：近节指骨朝外（−z）伸，指尖折回掌心。之后绕 z 转 turn_deg、绕 x 仰 tilt_deg、放大 scale。
    """
    pts = [(0.0, 0.0, 0.0)]                                                              # 0 手腕
    thumb = [(-0.35, 0.3), (-0.6, 0.55), (-0.8, 0.75), (-0.95, 0.95)] if thumb_out else \
            [(-0.3, 0.3), (-0.4, 0.5), (-0.2, 0.6), (0.0, 0.6)]
    pts += [(x, y, 0.0) for x, y in thumb]                                               # 1–4 拇指
    for k, bit in enumerate(fingers):                                                    # 5–20 四指：指根、PIP、DIP、指尖
        x = -0.3 + 0.2 * k
        pts += [(x, 0.9, 0.0), (x, 1.3, 0.0), (x, 1.55, 0.0), (x, 1.75, 0.0)] if bit == "1" else \
               [(x, 0.9, 0.0), (x, 1.0, -0.38), (x, 0.8, -0.45), (x, 0.72, -0.25)]
    a, b = math.radians(turn_deg), math.radians(tilt_deg)
    turn = np.array([[math.cos(a), -math.sin(a), 0], [math.sin(a), math.cos(a), 0], [0, 0, 1]])
    tilt = np.array([[1, 0, 0], [0, math.cos(b), -math.sin(b)], [0, math.sin(b), math.cos(b)]])
    return (np.array(pts) @ turn.T @ tilt.T * scale + (320.0, 240.0, 0.0)).tolist()


def check_classify() -> None:
    print("\n[1] 数手指的规则")
    for fingers, want, name in (("0000", ROCK, "四指都弯 → 石头"), ("1111", PAPER, "四指都直 → 布"),
                                ("1100", SCISSORS, "食指 + 中指直 → 剪刀")):
        got = {classify(skeleton(fingers, thumb, turn, tilt, scale))
               for thumb in (False, True) for turn in (0, 90, 200) for tilt in (0, 40, -60) for scale in (30, 300)}
        check(f"{name}（拇指 2 种摆法 × 3 个朝向 × 3 个俯仰 × 2 种大小）", got == {want}, f"得到 {got}")
    others = {f: classify(skeleton(f)) for f in ("1000", "0100", "1110", "0111", "0011", "1001", "0110")}
    check("其它组合（只伸食指、伸三根……）都不算", set(others.values()) == {None}, f"{others}")


# ---------------------------------------------------------------------------
# 2) 出拳逻辑
# ---------------------------------------------------------------------------
class Sim:
    """按 30 fps 喂 RpsGame，记下它每次要灵巧手换成什么。手掌长 100 像素。"""

    def __init__(self) -> None:
        self.game = RpsGame()
        self.t = 0.0
        self.sent: list[tuple[float, str]] = []   # (时刻, 手势)

    def feed(self, gesture, seconds: float = 0.0, frames: int = 0, shake: bool = False) -> "Sim":
        """gesture：rock / paper / scissors；"other" = 看到手但不是这三种；None = 画面里没有手。shake = 左右晃 ±150 像素、2.5 Hz。"""
        for _ in range(frames or round(seconds * FPS)):
            x = 300.0 + (150.0 * math.sin(2 * math.pi * 2.5 * self.t) if shake else 0.0)
            obs = None if gesture is None else HandObservation(None if gesture == "other" else gesture, x, 200.0, 100.0)
            pose = self.game.update(obs, self.t)
            if pose:
                self.sent.append((self.t, pose))
            self.t += 1 / FPS
        return self

    def poses(self) -> list[str]:
        return [p for _, p in self.sent]


def check_game() -> None:
    print("\n[2] 出拳逻辑")
    s = Sim().feed(ROCK, seconds=3.0, shake=True)
    check("晃着拳头数拍子 3 秒：不出拳", s.poses() == [] and s.game.human is None, f"{s.sent}")

    t0 = s.t
    s.feed(PAPER, frames=CONFIRM_FRAMES - 1)
    check(f"人出布，只看到 {CONFIRM_FRAMES - 1} 帧：还不出", s.poses() == [])
    s.feed(PAPER, frames=1)
    delay = (s.sent[-1][0] - t0) if s.sent else -1
    check(f"第 {CONFIRM_FRAMES} 帧出剪刀", s.poses() == [SCISSORS] and s.game.human == PAPER and s.game.answering == PAPER
          and abs(delay - (CONFIRM_FRAMES - 1) / FPS) < 1e-6, f"比第一帧晚 {delay * 1000:.0f} ms")
    check("这一拳最早看到的时刻 = 布的第一帧", abs(s.game.since - t0) < 1e-6)
    s.feed(PAPER, seconds=3.0)
    check("人举着布 3 秒：摆着剪刀不动", s.poses() == [SCISSORS])

    t0 = s.t
    s.feed(None, seconds=HOLD_S - 0.1)
    check(f"人收手不到 {HOLD_S} 秒：还摆着", s.poses() == [SCISSORS])
    s.feed(None, seconds=0.3)
    check("之后回到预备姿势", s.poses() == [SCISSORS, READY] and abs(s.sent[-1][0] - t0 - HOLD_S) < 2 / FPS
          and s.game.answering is None, f"收手后 {(s.sent[-1][0] - t0):.2f} s")

    t0 = s.t
    s.feed(ROCK, seconds=ROCK_STILL_S - 0.05)
    check(f"拳头停住不到 {ROCK_STILL_S} 秒：不出", s.poses() == [SCISSORS, READY])
    s.feed(ROCK, seconds=0.2)
    delay = s.sent[-1][0] - t0
    check("停够了：出布", s.poses() == [SCISSORS, READY, PAPER] and ROCK_STILL_S <= delay < ROCK_STILL_S + 2 / FPS
          and abs(s.game.since - t0) < 1e-6, f"拳头停住 {delay * 1000:.0f} ms 后")
    s.feed(ROCK, seconds=0.5, shake=True)
    check("拳头又晃起来（下一轮数拍子）：先摆着，不算新的一拳", s.poses()[-1] == PAPER and s.game.human is None)

    s = Sim().feed(SCISSORS, frames=CONFIRM_FRAMES)
    check("人出剪刀：从预备姿势出石头", s.poses() == [ROCK] and s.game.human == SCISSORS)

    s = Sim().feed(PAPER, frames=1).feed("other", frames=1).feed(SCISSORS, frames=1).feed(PAPER, frames=1)
    check("手势一帧一变（认错 / 手正张开到一半）：不出", s.poses() == [] and s.game.human is None)

    s = Sim().feed(PAPER, frames=CONFIRM_FRAMES).feed("other", frames=3).feed(PAPER, seconds=0.5)
    check("出了剪刀之后有几帧没认出来：不抖，也不算新的一拳", s.poses() == [SCISSORS] and s.game.answering == PAPER)

    s = Sim().feed(PAPER, frames=CONFIRM_FRAMES).feed(SCISSORS, frames=CONFIRM_FRAMES)
    check("人中途从布换成剪刀：跟着从剪刀换成石头", s.poses() == [SCISSORS, ROCK])

    # 同一拳不长时间摆着（手指顶在行程尽头，电机会热）
    s = Sim().feed(PAPER, seconds=MAX_SHOW_S - 0.5)
    check(f"人举着布不到 {MAX_SHOW_S:g} 秒：一直摆着剪刀", s.poses() == [SCISSORS])
    s.feed(PAPER, seconds=1.0)
    back = s.sent[-1][0] - s.sent[0][0] if len(s.sent) == 2 else -1
    check(f"摆满 {MAX_SHOW_S:g} 秒：收回预备姿势", s.poses() == [SCISSORS, READY] and MAX_SHOW_S < back < MAX_SHOW_S + 2 / FPS
          and s.game.answering is None, f"摆了 {back:.2f} s")
    s.feed(PAPER, seconds=5.0).feed("other", frames=3).feed(PAPER, seconds=5.0)
    check("人还举着同一个手势（中间有几帧没认出来也一样）：不再出", s.poses() == [SCISSORS, READY])
    s.feed(None, seconds=HOLD_S + 0.2).feed(PAPER, frames=CONFIRM_FRAMES)
    check("人收手之后再出布：照常出剪刀", s.poses() == [SCISSORS, READY, SCISSORS])
    s = Sim().feed(PAPER, seconds=MAX_SHOW_S + 1.0).feed(SCISSORS, frames=CONFIRM_FRAMES)
    check("收回之后人换成剪刀：马上出石头", s.poses() == [SCISSORS, READY, ROCK])

    rps_game.READY = ROCK   # 另一种设置：平时握拳（rps_game.py 里 READY 的说明）
    try:
        s = Sim().feed(SCISSORS, frames=CONFIRM_FRAMES)
        idle = s.poses() == [] and s.game.human == SCISSORS and s.game.answering == SCISSORS
        s.feed(SCISSORS, seconds=MAX_SHOW_S + 1.0)
        idle = idle and s.poses() == [] and s.game.answering == SCISSORS
        s.feed(None, seconds=HOLD_S + 0.2).feed(PAPER, frames=CONFIRM_FRAMES)
        check("READY 改成 ROCK（平时握拳）：人出剪刀认得出、但不用发指令；之后出布照常", idle and s.poses() == [SCISSORS],
              f"{s.poses()}")
    finally:
        rps_game.READY = READY


# ---------------------------------------------------------------------------
# 3) 灵巧手驱动（假 SDK）
# ---------------------------------------------------------------------------
class FakeCtx:
    """假灵巧手：指令一发就到位（stuck=True 时一动不动）。"""

    def __init__(self, unit_mode: str, stuck: bool = False) -> None:
        self.unit_mode = unit_mode
        self.stuck = stuck
        self.pos = [500] * 6
        self.calls: list[tuple] = []

    async def get_finger_unit_mode(self, slave_id):
        return self.unit_mode

    async def set_finger_unit_mode(self, slave_id, mode):
        self.calls.append(("unit", slave_id, mode))
        self.unit_mode = mode

    async def set_finger_positions_and_speeds(self, slave_id, positions, speeds):
        self.calls.append(("move", slave_id, list(positions), list(speeds)))
        if not self.stuck:
            self.pos = list(positions)

    async def get_motor_status(self, slave_id):
        return SimpleNamespace(positions=list(self.pos))


def fake_sdk(devices: list, ctx: FakeCtx):
    """bc_stark_sdk.main_mod 的替身：只有 Revo2Hand 用到的那几样。"""
    sdk = SimpleNamespace(FingerUnitMode=SimpleNamespace(Normalized="normalized", Physical="physical"),
                          detect_args=None, closed=[])

    async def auto_detect(scan_all=False, port=None, protocol=None):
        sdk.detect_args = (scan_all, port, protocol)
        return devices

    async def init_from_detected(device):
        return ctx

    async def close_device_handler(client):
        sdk.closed.append(client)

    sdk.auto_detect, sdk.init_from_detected, sdk.close_device_handler = auto_detect, init_from_detected, close_device_handler
    return sdk


DEVICE = SimpleNamespace(hardware_type="Revo2Basic", protocol_type="Modbus", port_name="/dev/fake", slave_id=0x7F,
                         serial_number="SN123", firmware_version="1.2.3")


@contextlib.contextmanager
def installed(sdk):
    """让 `from bc_stark_sdk import main_mod` 拿到假的。"""
    old = sys.modules.get("bc_stark_sdk")
    sys.modules["bc_stark_sdk"] = SimpleNamespace(main_mod=sdk)
    try:
        yield
    finally:
        if old is None:
            del sys.modules["bc_stark_sdk"]
        else:
            sys.modules["bc_stark_sdk"] = old


async def check_hand() -> None:
    print("\n[3] 灵巧手驱动（假 SDK）")
    cfg = hand_config
    ctx = FakeCtx("physical")
    sdk = fake_sdk([DEVICE], ctx)
    with installed(sdk):
        hand = Revo2Hand(port="", host="", dds="")
        info = await hand.open()
        check("没设 REVO2_PORT：自动检测所有口，找到第一只就停", sdk.detect_args == (False, None, None), f"{sdk.detect_args}")
        check("设备信息里有端口 / 从站号 / 序列号", all(s in info for s in ("/dev/fake", "0x7F", "SN123")), info)
        check("位置单位不是归一化：改成归一化", ctx.calls == [("unit", 0x7F, "normalized")], f"{ctx.calls}")
        ctx.calls.clear()
        for gesture in (ROCK, PAPER, SCISSORS):
            await hand.show(gesture)
        want = [("move", 0x7F, cfg.POSES[g], [cfg.SPEED] * 6) for g in (ROCK, PAPER, SCISSORS)]
        check("show(手势)：发出 config.POSES 的 6 个位置，速度 = SPEED（出拳），发给检测到的从站号", ctx.calls == want, f"{ctx.calls}")
        ctx.calls.clear()
        await hand.show(READY, cfg.SAFE_SPEED)
        check("show(手势, SAFE_SPEED)：按指定的速度发", ctx.calls == [("move", 0x7F, cfg.POSES[READY], [cfg.SAFE_SPEED] * 6)],
              f"{ctx.calls}")
        check("positions() 读回 6 个手指位置；reached() 判断到位", await hand.positions() == cfg.POSES[READY]
              and await hand.reached(READY) and not await hand.reached(ROCK))
        ctx.calls.clear()
        parked = await hand.park()
        check("park()：用 SAFE_SPEED 摆到停放姿势（张开），到位后返回 True",
              parked and ctx.calls == [("move", 0x7F, cfg.POSES[cfg.PARK], [cfg.SAFE_SPEED] * 6)], f"{parked} {ctx.calls}")
        await hand.close()
        await hand.close()
        check("close() 走 close_device_handler，重复调用只关一次", sdk.closed == [ctx])

    ctx = FakeCtx("normalized", stuck=True)
    sdk = fake_sdk([DEVICE], ctx)
    with installed(sdk):
        hand = Revo2Hand(port="/dev/tty.usbserial-1", host="", dds="")
        await hand.open()
        check("设了 REVO2_PORT：只在那个口上找", sdk.detect_args == (False, "/dev/tty.usbserial-1", None), f"{sdk.detect_args}")
        check("位置单位已经是归一化：不写", ctx.calls == [], f"{ctx.calls}")
        t0 = time.monotonic()
        parked = await hand.park(timeout=0.3)
        check("park()：手指没动（被挡住）时等到超时，返回 False", not parked and 0.3 <= time.monotonic() - t0 < 1.0)

    with installed(fake_sdk([], FakeCtx("normalized"))):
        try:
            await Revo2Hand(port="", host="", dds="").open()
            check("找不到灵巧手：抛 Revo2Error", False, "没有抛异常")
        except Revo2Error as e:
            check("找不到灵巧手：抛 Revo2Error，消息里提到 REVO2_PORT", "REVO2_PORT" in str(e), str(e))

    # TCP 桥接（REVO2_HOST）：在本机回环起真正的 BridgeServer（它下面的 SDK 是假的），走 TCP 验一遍
    from model_output.hand.bridge import BridgeServer, LocalRevo2

    r_ctx = FakeCtx("normalized")
    with installed(fake_sdk([DEVICE], r_ctx)):
        local = LocalRevo2()
        await local.open()
        bridge = BridgeServer(local)
        srv = await asyncio.start_server(bridge.handle_client, "127.0.0.1", 0)
        addr = f"127.0.0.1:{srv.sockets[0].getsockname()[1]}"
        try:
            # 只读的连接：连上、读信息、读位置、断开
            reader = Revo2Hand(host=addr, dds="")
            r_info = await reader.open()
            r_idle = await reader.positions()
            await reader.close()
            await asyncio.sleep(0.1)
            read_only_calls = list(r_ctx.calls)
            # 发指令的连接
            remote = Revo2Hand(host=addr, dds="")
            await remote.open()
            await remote.show(SCISSORS)
            await remote.set_positions([100, 0, 200, 300, 400, 500], 500)
            r_pos = await remote.positions()
            try:
                await remote.set_positions([0, 0, 0, 0, 0, 1001], 500)
                r_rejected = False
            except Revo2Error:
                r_rejected = True
            before_park = len(r_ctx.calls)
            r_parked = await remote.park()
            after_park = list(r_ctx.calls)
            await remote.close()
            await asyncio.sleep(0.1)
            # 没停放就断开的连接（模拟程序崩了）：桥接自己让手慢速张开
            crashed = Revo2Hand(host=addr, dds="")
            await crashed.open()
            await crashed.show(ROCK)
            await crashed.close()
            await asyncio.sleep(0.1)
            n_before_keep = len(r_ctx.calls)
            # 摆好姿势、要求保持（hand_pose.py：关机前攥着）：断开后桥接不张开
            keeper = Revo2Hand(host=addr, dds="")
            await keeper.open()
            await keeper.show(ROCK, cfg.SAFE_SPEED)
            await keeper.close(keep_pose=True)
            await asyncio.sleep(0.1)
        finally:
            srv.close()
            await local.close()
    park_cmd = ("move", 0x7F, cfg.POSES[cfg.PARK], [cfg.SAFE_SPEED] * 6)
    check("TCP 桥接：只读的连接（信息 + 位置）不发任何运动指令，断开时手也不动",
          "127.0.0.1:" in r_info and "SN123" in r_info and r_idle == [500] * 6 and read_only_calls == [],
          f"{r_info} calls={read_only_calls}")
    check("TCP 桥接：show / set_positions 原样到达灵巧手，positions 读回，超范围的位置被拒绝",
          after_park[:2] == [("move", 0x7F, cfg.POSES[SCISSORS], [cfg.SPEED] * 6),
                             ("move", 0x7F, [100, 0, 200, 300, 400, 500], [500] * 6)]
          and r_pos == [100, 0, 200, 300, 400, 500] and r_rejected and before_park == 2, f"{after_park}")
    check("TCP 桥接：park() 用 SAFE_SPEED 张开并等到位", r_parked and after_park[2:] == [park_cmd], f"{after_park[2:]}")
    check("TCP 桥接：发过指令的客户端断开后，桥接让手慢速张开（没停放就崩了也不会一直攥着）",
          r_ctx.calls[3:n_before_keep] == [park_cmd, ("move", 0x7F, cfg.POSES[ROCK], [cfg.SPEED] * 6), park_cmd],
          f"{r_ctx.calls[3:n_before_keep]}")
    check("TCP 桥接：close(keep_pose=True)——断开后手留在摆好的姿势上，桥接不张开",
          r_ctx.calls[n_before_keep:] == [("move", 0x7F, cfg.POSES[ROCK], [cfg.SAFE_SPEED] * 6)] and bridge.keep,
          f"{r_ctx.calls[n_before_keep:]}")

    bad = {g: p for g, p in cfg.POSES.items() if not (len(p) == 6 and all(isinstance(v, int) and 0 <= v <= 1000 for v in p))}
    check("config.POSES 每个手势都是 6 个 0～1000 的整数；有 石头 / 剪刀 / 布、预备姿势（rps_game.READY）和停放姿势（PARK）",
          not bad and set(cfg.POSES) >= {ROCK, PAPER, SCISSORS, READY, cfg.PARK}, f"{bad}")
    fastest = max(math.radians(cfg.SAFE_SPEED / 1000 * v) for v in DOC_MAX_SPEED_DEG_S)
    check("SAFE_SPEED 按文档的默认最大速度换算，最快的关节不超过 0.5 rad/s；SPEED 在 1～1000",
          fastest <= 0.5 and 1 <= cfg.SAFE_SPEED <= cfg.SPEED <= 1000, f"SAFE_SPEED={cfg.SAFE_SPEED} → 最快 {fastest:.3f} rad/s")
    mid = [g for g, p in cfg.POSES.items() if all(0 < v < 1000 for v in p[2:])]
    check("预备姿势的四指停在行程中间（不顶着限位），可以长时间摆着", READY in mid, f"四指都在中间的手势：{mid}")


# ---------------------------------------------------------------------------
# 4) 主循环（假相机 / 假识别器 / 假灵巧手）
# ---------------------------------------------------------------------------
class FakeCam:
    """latest_jpeg()：每一帧连着返回两次（同一个对象），再换下一帧；放完后一直返回最后一帧。"""

    def __init__(self, frames: list) -> None:
        self.frames = frames
        self.calls = 0

    def latest_jpeg(self):
        i = min(self.calls // 2, len(self.frames) - 1)
        self.calls += 1
        return self.frames[i]


class FakeRecognizer:
    def __init__(self) -> None:
        self.seen: list = []

    def recognize(self, frame):
        self.seen.append(frame)
        gesture = frame.split(b"-")[0].decode()
        return None if gesture == "none" else HandObservation(gesture, 300.0, 200.0, 100.0)


class FakeHand:
    def __init__(self) -> None:
        self.sent: list[tuple] = []   # (手势, 速度；None = 默认的出拳速度)

    async def show(self, gesture: str, speed=None) -> None:
        self.sent.append((gesture, speed))


async def run_play(cam, rec, hand, seconds: float) -> None:
    task = asyncio.create_task(rps_game.play(cam, rec, hand))
    await asyncio.sleep(seconds)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def check_play() -> None:
    print("\n[4] 主循环")
    rps_game.log.setLevel(logging.WARNING)   # 不让"你出 … → 我出 …"的日志混进检查结果里
    rps_game.HOLD_S = 0.05                   # 这一步用真的时钟，把"收手多久后收回"调短
    try:
        frames = ([None, b"paper-1", b"paper-2", b"paper-3"] + [b"none-%d" % i for i in range(40)]
                  + [b"scissors-1", b"scissors-2"])
        cam, rec, hand = FakeCam(frames), FakeRecognizer(), FakeHand()
        await run_play(cam, rec, hand, 0.6)
        check("还没有画面时（None）等着；之后每一帧只识别一次、按顺序", rec.seen == frames[1:], f"识别了 {len(rec.seen)} 帧")
        check("出拳用默认速度（全速），收回预备姿势用 SAFE_SPEED；手势变了才发指令",
              hand.sent == [(SCISSORS, None), (READY, hand_config.SAFE_SPEED), (ROCK, None)], f"{hand.sent}")

        cam, rec = FakeCam([b"paper-1", b"paper-2"]), FakeRecognizer()
        await run_play(cam, rec, None, 0.1)
        check("hand=None（--no-hand）：照常识别，不报错", rec.seen == [b"paper-1", b"paper-2"])
    finally:
        rps_game.HOLD_S = HOLD_S


# ---------------------------------------------------------------------------
# 5) 识别器（真的 MediaPipe 模型）
# ---------------------------------------------------------------------------
def check_recognizer() -> None:
    print("\n[5] 识别器（MediaPipe）")
    try:
        rec = GestureRecognizer()
    except ImportError as e:
        check("mediapipe 能 import", False, f"{e}；安装方式见 requirements.txt")
        return
    ok, buf = cv2.imencode(".jpg", np.full((360, 640, 3), 90, np.uint8))
    blank = buf.tobytes()
    check("模型加载成功；没有手的画面 → None", ok and rec.recognize(blank) is None)
    check("不是 JPEG 的数据 → None（不抛异常）", rec.recognize(b"not a jpeg") is None)
    t0 = time.perf_counter()
    for _ in range(30):
        rec.recognize(blank)
    print(f"  ℹ️  没有手的 640×360 画面，一帧 {(time.perf_counter() - t0) / 30 * 1000:.1f} ms"
          "（画面里有手、进入跟踪之后更快）")
    rec.close()


# ---------------------------------------------------------------------------
# 6) robot_view 的灵巧手增量接口（robot_view/hand.py，离线）
# ---------------------------------------------------------------------------
def check_robot_view_hand() -> None:
    print("\n[6] robot_view 灵巧手增量接口（/api/hand）")
    import mujoco
    from fastapi.testclient import TestClient
    from robot_view.hand import HandController, build_hand_router
    from robot_view.model import load_r1
    from robot_view.pose import place_standing
    from robot_view.scene_export import body_poses, export_scene
    from robot_view.server import create_app

    r1 = load_r1()
    data = mujoco.MjData(r1.model)
    place_standing(r1, data)
    hand = HandController(real_hand=False)
    app = create_app(r1.model, export_scene(r1.model),
                     lambda: {"t": 0.0, "rtf": 1.0, **body_poses(data), "hand": hand.state()}, "sim")
    app.include_router(build_hand_router(hand))
    client = TestClient(app)

    r_idx = client.get("/")
    r_js = client.get("/static/revo2_hand.js")
    r_scene = client.get("/api/scene")
    r_post = client.post("/api/hand", json={"gesture": SCISSORS, "speed": hand_config.SPEED})
    r_get = client.get("/api/hand")
    r_bad = client.post("/api/hand", json={"gesture": "unknown"})

    check("原 8010 入口 / 和静态灵巧手模块 /static/revo2_hand.js 可访问",
          r_idx.status_code == 200 and r_js.status_code == 200)
    check("/api/scene 保持 R1 场景并在 poses 里带上 hand 字段",
          r_scene.status_code == 200 and "hand" in r_scene.json()["poses"])
    check("POST /api/hand 更新灵巧手目标和速度，GET /api/hand 读回一致",
          r_post.status_code == 200 and r_get.json()["gesture"] == SCISSORS
          and r_get.json()["positions"] == hand_config.POSES[SCISSORS]
          and not r_get.json()["connected"])
    r_bad2 = [client.post("/api/hand", json=body).status_code for body in (
        {"gesture": ROCK, "speed": 0}, {"gesture": ROCK, "speed": "fast"}, {"positions": [0, 0, 0, 0, 0]}, {})]
    check("非法手势 / 速度 / 位置返回 400", r_bad.status_code == 400 and r_bad2 == [400] * 4, f"{r_bad2}")

    class StubHand:
        """连着的真手的替身：记下收到的指令；fail=True 时模拟连接断了。"""

        def __init__(self) -> None:
            self.sent: list = []
            self.fail = False

        async def set_positions(self, positions, speed) -> None:
            if self.fail:
                raise Revo2Error("连接断了")
            self.sent.append((list(positions), speed))

    stub = hand._hand = StubHand()
    r_ok = client.post("/api/hand", json={"gesture": ROCK})
    stub.fail = True
    r_fail = client.post("/api/hand", json={"gesture": PAPER, "speed": hand_config.SAFE_SPEED})
    after_fail = client.get("/api/hand").json()
    hand._hand = None
    check("连着真手：指令原样发给真手（不给速度 = 出拳的全速），状态里 connected = true",
          r_ok.status_code == 200 and r_ok.json()["connected"] and stub.sent == [(hand_config.POSES[ROCK], hand_config.SPEED)],
          f"{stub.sent}")
    check("发给真手失败：接口返回 502，3D 画面的状态不变（不假装手动了）",
          r_fail.status_code == 502 and after_fail["gesture"] == ROCK and after_fail["positions"] == hand_config.POSES[ROCK],
          f"{r_fail.status_code} {after_fail['gesture']}")

    # robot_view 要先读 .env 再 import 灵巧手配置，否则 .env 里的 REVO2_HOST / REVO2_DDS 对它不生效。
    # 另起一个进程：把 load_dotenv 换成"读到 REVO2_HOST=9.9.9.9:8015"（不碰真的 .env），import robot_view 的入口，看配置读到没有
    code = ("import os, dotenv; os.environ.pop('REVO2_HOST', None); "
            "dotenv.load_dotenv = lambda *a, **k: os.environ.setdefault('REVO2_HOST', '9.9.9.9:8015'); "
            "import robot_view.__main__; from model_output.hand import config; print('HOST=' + config.HOST)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    check("robot_view 先读 .env、再 import 灵巧手配置（.env 里的 REVO2_HOST / REVO2_DDS / REVO2_PORT 对它生效）",
          "HOST=9.9.9.9:8015" in out.stdout, (out.stdout + out.stderr).strip()[-200:])


# ---------------------------------------------------------------------------
# 7) DDS 连法（REVO2_DDS）：宇树 brainco_hand_service 的替身，本机回环
# ---------------------------------------------------------------------------
async def check_dds_link() -> None:
    print("\n[7] DDS 连法（REVO2_DDS）：假的宇树 brainco_hand_service，本机回环 lo0 / DDS 域 1（和真机隔开）")
    try:
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelPublisher, ChannelSubscriber
        from unitree_sdk2py.idl.default import unitree_go_msg_dds__MotorState_
        from unitree_sdk2py.idl.unitree_go.msg.dds_ import MotorCmds_, MotorStates_
    except ImportError as e:
        print(f"  ℹ️  没装宇树 SDK（{e}），跳过")
        return
    cfg, f32 = hand_config, np.float32

    class FakeBraincoServer:
        """
        照官方 brainco_hand_service 的 main.cpp：收 rt/brainco/<手>/cmd，位置 / 速度按 uint16(clamp(x, 0, 1) × 1000) 取整
        （float32 运算、截断）；100 Hz 发 rt/brainco/<手>/state。手指一步到位。
        """

        def __init__(self, side: str) -> None:
            self.received: list = []        # 每条收到的指令：(6 个位置, 6 个速度)
            self.pos = [0] * 6
            self.running = True
            self._sub = ChannelSubscriber(f"rt/brainco/{side}/cmd", MotorCmds_)
            self._sub.Init(self._on_cmd, 50)
            self._pub = ChannelPublisher(f"rt/brainco/{side}/state", MotorStates_)
            self._pub.Init()
            threading.Thread(target=self._loop, daemon=True).start()

        @staticmethod
        def _to_int(x: float) -> int:
            return int(np.uint16(np.clip(f32(x), f32(0), f32(1)) * f32(1000)))

        def _on_cmd(self, m) -> None:
            self.pos = [self._to_int(c.q) for c in m.cmds]
            self.received.append((self.pos, [self._to_int(c.dq) for c in m.cmds]))

        def _loop(self) -> None:
            msg = MotorStates_([unitree_go_msg_dds__MotorState_() for _ in range(6)])
            while True:
                if self.running:
                    for state, p in zip(msg.states, self.pos):
                        state.q = p / 1000.0
                    self._pub.Write(msg)
                time.sleep(0.01)

    ChannelFactoryInitialize(1, "lo0")
    srv = FakeBraincoServer("right")
    hand = Revo2Hand(dds="right", host="", iface="lo0", dds_domain=1)
    info = await hand.open()
    await asyncio.sleep(0.2)
    check("连接：等到状态话题就算连上；只订阅，不发任何指令",
          "brainco_hand_service" in info and "rt/brainco/right" in info and srv.received == []
          and await hand.positions() == [0] * 6, f"{info}；收到指令 {len(srv.received)} 条")

    await hand.show(SCISSORS)
    await asyncio.sleep(0.3)
    n_burst = len(srv.received)
    odd = [251, 253, 502, 506, 511, 999]    # 不加 0.5 的话，前 5 个经过服务那边的 float32 截断会少 1
    await hand.set_positions(odd, 251)
    await asyncio.sleep(0.3)
    pos = await hand.positions()
    parked = await hand.park()
    await asyncio.sleep(0.2)
    distinct = [k for k, _ in itertools.groupby(srv.received)]
    check(f"show()：服务收到的位置 / 速度和 POSES、SPEED 一个数不差；一条指令共发 {1 + _DdsLink.REPEATS} 次（补发防丢）后就不再发",
          distinct[:1] == [(cfg.POSES[SCISSORS], [cfg.SPEED] * 6)] and 2 <= n_burst <= 1 + _DdsLink.REPEATS,
          f"收到 {n_burst} 次：{distinct[:1]}")
    check("set_positions()：任意位置 / 速度经过服务的取整后原样还原；positions() 从状态话题读回",
          distinct[1:2] == [(odd, [251] * 6)] and pos == odd, f"{distinct[1:2]} 读回 {pos}")
    check("park()：用 SAFE_SPEED 张开，读状态等到位", parked and distinct[2:] == [(cfg.POSES[cfg.PARK], [cfg.SAFE_SPEED] * 6)],
          f"{distinct[2:]}")

    old = _DdsLink.STALE_S, _DdsLink.STATE_WAIT_S
    _DdsLink.STALE_S, _DdsLink.STATE_WAIT_S = 0.3, 0.6
    try:
        srv.running = False                 # 服务停了 / 网线断了：状态话题断流
        await asyncio.sleep(0.5)
        try:
            await hand.positions()
            check("状态断流：positions() 报错", False, "没有抛异常")
        except Revo2Error as e:
            check("状态断流：positions() 报错（不拿旧位置当新的）", "brainco_hand_server" in str(e), str(e))
        try:
            await hand.show(ROCK)
            raised = ""
        except Revo2Error as e:
            raised = str(e)
        await asyncio.sleep(0.2)            # 等替身那边收到
        check("状态断流：show() 照样把指令发出去，然后报错（手多半没收到，不能当成发成功了）",
              "手多半没收到" in raised and srv.received[-1] == (cfg.POSES[ROCK], [cfg.SPEED] * 6), raised or "没有抛异常")
        await hand.close()
        try:
            await Revo2Hand(dds="left", host="", iface="lo0", dds_domain=1).open()   # 左手没有服务
            check("没有服务：连接报错", False, "没有抛异常")
        except Revo2Error as e:
            check("那只手没有服务在跑：连接报错，说明要查什么", "brainco_hand_server" in str(e) and "REVO2_DDS=left" in str(e), str(e))
    finally:
        _DdsLink.STALE_S, _DdsLink.STATE_WAIT_S = old


def main() -> None:
    check_classify()
    check_game()
    asyncio.run(check_hand())
    asyncio.run(check_play())
    check_recognizer()
    check_robot_view_hand()
    asyncio.run(check_dds_link())
    print()
    if failed:
        print(f"❌ {failed} 条没过")
        sys.exit(1)
    print("✅ 全部通过")


if __name__ == "__main__":
    main()
