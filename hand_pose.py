"""
把 Revo 2 灵巧手摆成一个姿势，到位后退出，手留在那个姿势上。
（rps_game.py、robot_view、checks/check_revo2_hand.py 退出时都会把手张开；这个不会。）关机前要让手攥着就用它。

用法（在仓库根目录；灵巧手怎么连按 .env，见 README 第 7 节）:
    .venv/bin/python hand_pose.py                          只读：打印设备信息和 6 个手指的当前位置，手不动
    .venv/bin/python hand_pose.py rock                     握拳（关机前用）
    .venv/bin/python hand_pose.py paper                    张开
    .venv/bin/python hand_pose.py ready                    预备姿势（四指半握）；还有 scissors
    .venv/bin/python hand_pose.py 400,0,900,900,900,900    直接给 6 个位置，试手势用（试好了写进 model_output/hand/config.py 的 POSES）
                                                           顺序：拇指尖部、拇指根部、食指、中指、无名指、小指；0 = 张开，1000 = 弯曲

一律慢速（SAFE_SPEED，每个关节不超过 0.5 rad/s）：发一条"目标位置 + 速度"，读手指的实际位置等到位（最多 6 秒），然后断开。

注意:
  - 先把 rps_game.py 和 robot_view（DEVICE=r1）停掉再用：它们退出时会把手张开，把这里摆好的姿势冲掉；
    同一只手也只该有一个程序在控制。发现 robot_view 正连着灵巧手时这个脚本会直接退出
  - 通着电攥着不要太久：握拳时四指顶在行程尽头，电机一直出力会发热。摆好就关机；不关机的话用 paper 张开
  - 按灵巧手的文档，下次上电它会自己做一遍校准，校准时手指全部张开
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import urllib.request
from typing import Optional

from dotenv import load_dotenv

load_dotenv(".env")
from model_output.actions import config as actions_config  # noqa: E402
from model_output.hand import Revo2Error, Revo2Hand, config  # noqa: E402

FINGERS = "顺序：拇指尖部、拇指根部、食指、中指、无名指、小指；0 = 张开，1000 = 弯曲"


def parse_target(arg: str) -> tuple[str, list[int]]:
    """姿势名（config.POSES 的键）或 6 个用逗号隔开的 0～1000 的整数 → (给人看的名字, 6 个位置)。"""
    if arg in config.POSES:
        return arg, list(config.POSES[arg])
    try:
        positions = [int(v) for v in arg.split(",")]
    except ValueError:
        positions = []
    if len(positions) != 6 or not all(0 <= v <= 1000 for v in positions):
        raise SystemExit(f"不认识的姿势 {arg!r}。可以用：{' / '.join(config.POSES)}，或者 6 个用逗号隔开的 0～1000 的整数（{FINGERS}）")
    return "自定义", positions


def robot_view_has_the_hand() -> bool:
    """robot_view 开着、并且连着真的灵巧手。"""
    try:
        with urllib.request.urlopen(actions_config.ROBOT_VIEW_URL + "/api/hand", timeout=0.5) as r:
            return bool(json.loads(r.read()).get("connected"))
    except Exception:  # noqa: BLE001  没开 / 连不上 = 没有
        return False


async def main(target: Optional[tuple[str, list[int]]]) -> int:
    if target and robot_view_has_the_hand():
        print(f"❌ robot_view（{actions_config.ROBOT_VIEW_URL}）正连着灵巧手：它退出时会把手张开，把这里摆的姿势冲掉。"
              "先把 rps_game.py 和 robot_view 停掉（Ctrl-C），再运行这个脚本")
        return 1
    hand = Revo2Hand()
    print(f"连接灵巧手（{hand.where()}）")
    try:
        print(f"  ✅ {await hand.open()}")
    except Revo2Error as e:
        print(f"  ❌ {e}")
        return 1
    try:
        print(f"  当前手指位置 {await hand.positions()}（{FINGERS}）")
        if target is None:
            return 0
        name, positions = target
        print(f"慢速（速度 {config.SAFE_SPEED}/1000）摆成 {name} {positions} …")
        await hand.set_positions(positions, config.SAFE_SPEED)
        deadline = time.monotonic() + config.PARK_TIMEOUT_S
        while True:
            actual = await hand.positions()
            if all(abs(a - p) <= config.TOLERANCE for a, p in zip(actual, positions)):
                print(f"  ✅ 到位：{actual}。手会留在这个姿势上")
                if any(p >= 900 for p in positions):
                    print("  ⚠️  有手指顶在弯曲的尽头：通着电不要攥太久（电机会热）。摆好就关机；不关机就 hand_pose.py paper 张开")
                return 0
            if time.monotonic() > deadline:
                print(f"  ❌ {config.PARK_TIMEOUT_S:g} 秒内没到位（目标 {positions}，实际 {actual}）——手指被挡住了，或者这组位置这只手摆不到。"
                      "手还在往目标使劲：hand_pose.py paper 可以张开")
                return 1
            await asyncio.sleep(0.05)
    except Revo2Error as e:
        print(f"  ❌ {e}")
        return 1
    finally:
        await hand.close(keep_pose=True)


if __name__ == "__main__":
    if len(sys.argv) > 2 or (len(sys.argv) == 2 and sys.argv[1] in ("-h", "--help")):
        print(__doc__)
        sys.exit(0 if len(sys.argv) == 2 else 2)
    try:
        sys.exit(asyncio.run(main(parse_target(sys.argv[1]) if len(sys.argv) == 2 else None)))
    except KeyboardInterrupt:
        print("\n已中断（手会继续走到刚才给的目标位置，然后留在那里）")
        sys.exit(130)
