"""
灵巧手输出：把手势摆到 R1 手腕上的 BrainCo Revo 2 灵巧手上（石头剪刀布用：rps_game.py、robot_view/hand.py）。

    revo2.py    Revo2Hand：连接（本机串口 / 宇树官方 DDS 服务 / TCP 桥接，按 .env 选）、摆手势、读手指位置、停放
    config.py   怎么连、两档速度、各个手势每根手指的位置
    bridge.py   单文件的 TCP 桥接，拷到机器人的机载电脑上跑（那边没有宇树官方灵巧手服务时才用）；本机不 import 它
"""
from . import config
from .revo2 import Revo2Error, Revo2Hand

__all__ = ["Revo2Error", "Revo2Hand", "config"]
