"""检查 Revo 2 灵巧手（要连着灵巧手并通电）。怎么连按 .env：REVO2_DDS / REVO2_HOST / REVO2_PORT（说明在 model_output/hand/config.py）。

    --info      只读，手不会动。第一次上真机先跑这个：
                  · DEVICE=r1 时先在机器人网络上找宇树官方灵巧手服务的 DDS 话题（rt/brainco/…），告诉你 .env 该怎么设
                  · 按 .env 的连法连上灵巧手，打印设备信息和 6 个手指的当前位置
    （不加参数）  慢速（SAFE_SPEED，每个关节不超过 0.5 rad/s）依次摆 预备 → 石头 → 预备 → 布 → 预备 → 剪刀：每 20 ms 读一次
                手指位置，确认每个手势都能到位。对着看摆得像不像。有一个没到位（手指互相挡、被东西挡）就停下，不往下摆——
                去改 model_output/hand/config.py 的 POSES
    --fast      慢速那一遍全部到位之后，再用出拳的速度（SPEED，全速）摆一遍并计时：
                "预备 → 石头 / 布 / 剪刀"这三段就是玩的时候灵巧手出一拳要的时间

会动的两种（不加参数 / --fast）：手指周围别放东西，手别伸进去。结束 / 出错 / Ctrl-C / 被 kill 时都先慢速张开（停放）、等到位，再断开。
同一只手同一时间只让一个程序控制：别和 robot_view（DEVICE=r1）、rps_game.py 同时开。

用法（在仓库根目录）:
    .venv/bin/python -m checks.check_revo2_hand --info     只读
    .venv/bin/python -m checks.check_revo2_hand            慢速摆一遍
    .venv/bin/python -m checks.check_revo2_hand --fast     慢速没问题之后，再量全速多久到位
    加 -y：不等回车确认
退出码：连上了 / 摆过的手势全部到位 0；没连上 / 有没到位的 1。
"""
import argparse
import asyncio
import os
import signal
import sys
import time
from typing import Optional

from dotenv import load_dotenv

load_dotenv(".env")
from model_output.hand import Revo2Error, Revo2Hand, config  # noqa: E402

ORDER = ("ready", "rock", "ready", "paper", "ready", "scissors")
NAME = {"rock": "石头", "paper": "布", "scissors": "剪刀", "ready": "预备"}
SLOW_TIMEOUT_S = 6.0    # 慢速：这么久还没到位就算没到（SAFE_SPEED 下四指走全程约 3.3 s）
FAST_TIMEOUT_S = 2.0    # 全速
PAUSE_S = 1.0           # 每个手势摆好后停一下，方便看
POLL_S = 0.02           # 多久读一次手指位置
FINGERS = "顺序：拇指尖部、拇指根部、食指、中指、无名指、小指；0 = 张开，1000 = 弯曲"


def robot_topics(iface: str, wait_s: float = 2.0) -> Optional[list[str]]:
    """机器人网络上现在有哪些 DDS 话题在发布（只读，不发任何东西）。DDS 起不来（网卡不存在等）返回 None。"""
    try:
        from cyclonedds.builtin import BuiltinDataReader, BuiltinTopicDcpsPublication
        from cyclonedds.domain import DomainParticipant
        from unitree_sdk2py.core.channel import ChannelFactoryInitialize

        ChannelFactoryInitialize(0, iface)
        participant = DomainParticipant(0)      # 要留着这个变量：被回收的话下面的 reader 跟着失效
        reader = BuiltinDataReader(participant, BuiltinTopicDcpsPublication)
        time.sleep(wait_s)
        return sorted({s.topic_name for s in reader.take(N=500)})
    except Exception as e:  # noqa: BLE001
        print(f"  ❌ 网卡 {iface} 上 DDS 起不来：{e}。网线 / 转接器插上了吗、.env 的 ROBOT_IFACE 对吗")
        return None


def look_for_official_service() -> bool:
    """--info 的第一步（DEVICE=r1 时）。返回 False = 该先改 .env，后面不用试了。"""
    iface = os.getenv("ROBOT_IFACE", "eth0")
    print(f"[0] 机器人网络（网卡 {iface}）上找宇树官方灵巧手服务 brainco_hand_service 的话题，约 2 秒…")
    topics = robot_topics(iface)
    if topics is None:
        return True                              # 接着试 .env 里的连法（它自己会报连不上的原因）
    hands = sorted({t.split("/")[2] for t in topics if t.startswith("rt/brainco/") and t.endswith("/state")})
    print(f"  在线的 DDS 话题 {len(topics)} 个" + ("" if topics else "——一个都没有：机器人开机了吗、网线通吗"))
    if hands:
        print(f"  ✅ 官方服务在跑，它连着的手：{' / '.join(hands)}（rt/brainco/<手>/state）")
        # 两只手都在：.env 里填的那只出拳，另一只没人给它发指令、不会动。默认建议右手（robot_view 网页里的灵巧手画在右手腕上）
        pick = "right" if "right" in hands else hands[0]
        both = "（两只手都在：填哪只就是哪只出拳，另一只不动）" if len(hands) > 1 else ""
        if config.HOST:
            print("  ⚠️  .env 里设的是 REVO2_HOST（TCP 桥接）。官方服务已经占着灵巧手的串口，bridge.py 打不开同一个串口；"
                  f"建议去掉 REVO2_HOST，改成 REVO2_DDS={pick}{both}")
        elif not config.DDS:
            print(f"  👉 在 .env 里加一行 REVO2_DDS={pick}{both}，再跑一次")
            return False
        elif config.DDS not in hands:
            print(f"  ⚠️  .env 里是 REVO2_DDS={config.DDS}，但官方服务连着的是 {' / '.join(hands)}")
    else:
        print("  没有 rt/brainco/… 话题：机载电脑上没有在跑官方的 brainco_hand_server（或者它没找到手）")
        if config.DDS:
            print(f"  ⚠️  .env 里设了 REVO2_DDS={config.DDS}，要靠这个服务。到机载电脑上把它启动起来"
                  "（https://github.com/unitreerobotics/brainco_hand_service）")
        elif not config.HOST:
            print("  👉 灵巧手接在机载电脑上的话，二选一：在机载电脑上装并启动官方的 brainco_hand_service（然后 .env 设 REVO2_DDS），"
                  "或者在机载电脑上跑 model_output/hand/bridge.py（然后 .env 设 REVO2_HOST）")
    return True


async def show_info(hand: Revo2Hand) -> int:
    """连上、读设备信息和手指位置。不发任何运动指令，也不停放。"""
    print(f"[1] 连接灵巧手（{hand.where()}）")
    try:
        print(f"  ✅ {await hand.open()}")
        print(f"  当前手指位置 {await hand.positions()}（{FINGERS}）")
        return 0
    except Revo2Error as e:
        print(f"  ❌ {e}")
        return 1
    finally:
        await hand.close()


async def show_and_time(hand: Revo2Hand, gesture: str, speed: int, timeout: float) -> bool:
    """摆一个手势并等它到位；打印用时。到位返回 True。"""
    target = config.POSES[gesture]
    t0 = time.monotonic()
    await hand.show(gesture, speed)
    sent_ms = (time.monotonic() - t0) * 1000
    while True:
        pos = await hand.positions()
        elapsed = time.monotonic() - t0
        if all(abs(p - t) <= config.TOLERANCE for p, t in zip(pos, target)):
            print(f"  ✅ {NAME[gesture]}：发指令用了 {sent_ms:.0f} ms，{elapsed * 1000:.0f} ms 到位，位置 {pos}")
            return True
        if elapsed > timeout:
            print(f"  ❌ {NAME[gesture]}：{timeout:g} s 内没到位（目标 {target}，实际 {pos}）——"
                  "手指被挡住了，或者这组位置这只手摆不到")
            return False
        await asyncio.sleep(POLL_S)


async def run_pass(hand: Revo2Hand, speed: int, timeout: float) -> bool:
    for gesture in ORDER:
        if not await show_and_time(hand, gesture, speed, timeout):
            return False
        await asyncio.sleep(PAUSE_S)
    return True


async def main(fast: bool) -> int:
    hand = Revo2Hand()
    print(f"[1] 连接灵巧手（{hand.where()}）")
    try:
        print(f"  ✅ {await hand.open()}")
    except Revo2Error as e:
        print(f"  ❌ {e}")
        return 1
    ok = False
    try:
        print(f"  当前手指位置 {await hand.positions()}（{FINGERS}）")
        order = " → ".join(NAME[g] for g in ORDER)
        print(f"\n[2] 慢速（速度 {config.SAFE_SPEED}/1000）依次摆 {order}")
        ok = await run_pass(hand, config.SAFE_SPEED, SLOW_TIMEOUT_S)
        if not ok:
            print("  ⏹  有手势没到位，后面的不摆了")
        elif fast:
            print(f"\n[3] 出拳的速度（{config.SPEED}/1000）依次摆 {order}")
            ok = await run_pass(hand, config.SPEED, FAST_TIMEOUT_S)
        else:
            print("  慢速全部到位。摆得像的话，再跑一次加 --fast 量全速多久到位")
    except Revo2Error as e:
        print(f"  ❌ {e}")
        ok = False
    finally:
        print("\n  ⏹  慢速张开（停放）后断开……")
        try:
            if not await hand.park():
                print(f"  ⚠️  {config.PARK_TIMEOUT_S:g} s 内没有张开到位（被挡住了？）")
        except Revo2Error as e:
            print(f"  ⚠️  停放的指令没发成功：{e}")
        finally:
            await hand.close()
    return 0 if ok else 1


def _interrupt(signum, frame) -> None:
    raise KeyboardInterrupt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="检查 Revo 2 灵巧手：--info 只读；默认慢速摆一遍手势；--fast 再量全速")
    parser.add_argument("--info", action="store_true", help="只读：找官方服务的话题、连上、打印设备信息和手指位置。手不会动")
    parser.add_argument("--fast", action="store_true", help="慢速全部到位之后，再用出拳的速度（全速）摆一遍并计时")
    parser.add_argument("-y", "--yes", action="store_true", help="不等回车确认")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, _interrupt)   # 被 kill 和 Ctrl-C 走同一条路：先停放再退出
    try:
        if args.info:
            if os.getenv("DEVICE", "mac").lower() == "r1" and not look_for_official_service():
                sys.exit(1)
            sys.exit(asyncio.run(show_info(Revo2Hand())))
        if not args.yes:
            # 确认放在连接之前：连上之后程序不再停下来等输入
            input("灵巧手会动" + ("，第二遍是全速" if args.fast else "（慢速）") + "：周围清空了吗？按回车开始（Ctrl-C 取消）……")
        sys.exit(asyncio.run(main(args.fast)))
    except KeyboardInterrupt:
        print("\n已中断")
        sys.exit(130)
