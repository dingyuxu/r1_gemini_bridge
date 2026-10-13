"""
R1 SDK 连通性测试（不涉及 Gemini）。
按官方 example/r1/high_level/r1_loco_client_example.py 精简，速度更保守。

用法:  .venv/bin/python test_sdk.py <网卡名>     例如  .venv/bin/python test_sdk.py en7
"""
import sys
import time

from unitree_sdk2py.core.channel import ChannelFactoryInitialize
from unitree_sdk2py.r1.loco.r1_loco_client import LocoClient

MENU = """
  0  damp          阻尼（软）
  1  stance        平衡站立
  2  start         进入运控模式 (811)  ← 需先吊起或已稳定站立
  3  forward       前进 0.3 m/s × 1 s
  4  lateral       左移 0.2 m/s × 1 s
  5  rotate        左转 0.5 rad/s × 1 s
  6  stop          停止
  9  wave          挥手
  10 wave_turn     转身挥手
  11 shake         握手（伸出→3s→收回）
  12 lie2stand     躺→站
  13 stand2lie     站→躺
  q  退出
"""

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    print("⚠️  确保机器人周围 2 米无障碍，遥控器急停在手。")
    input("按回车继续...")

    ChannelFactoryInitialize(0, sys.argv[1])
    loco = LocoClient()
    loco.SetTimeout(10.0)
    loco.Init()
    print("✅ LocoClient 初始化完成")

    while True:
        print(MENU)
        c = input("> ").strip()
        if c == "q":
            loco.StopMove()
            break
        elif c == "0":
            loco.Damp()
        elif c == "1":
            loco.Stance()
        elif c == "2":
            loco.Start()
        elif c == "3":
            loco.SetVelocity(0.3, 0, 0, 1.0)
        elif c == "4":
            loco.SetVelocity(0, 0.2, 0, 1.0)
        elif c == "5":
            loco.SetVelocity(0, 0, 0.5, 1.0)
        elif c == "6":
            loco.StopMove()
        elif c == "9":
            loco.WaveHand()
        elif c == "10":
            loco.WaveHand(True)
        elif c == "11":
            loco.ShakeHand(); time.sleep(3); loco.ShakeHand()
        elif c == "12":
            loco.Stance(); time.sleep(3); loco.Lie2StandUp()
        elif c == "13":
            loco.StandUp2Lie()
        else:
            print("未知选项")
        time.sleep(1)
