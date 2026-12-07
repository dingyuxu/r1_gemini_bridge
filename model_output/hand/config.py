"""
Revo 2 灵巧手参数：怎么连、手指动多快、各个手势每根手指摆到哪。
"""
from __future__ import annotations

import os

# ---- 灵巧手怎么连（.env 里选，按下面的顺序判断；连接的代码在 revo2.py）----
#   REVO2_HOST=<IP[:端口]>   灵巧手接在机器人的机载电脑上，那台电脑上跑着本目录的 bridge.py（TCP，默认端口 8015）
#   REVO2_DDS=left|right     灵巧手接在机器人的机载电脑上，那台电脑上跑着宇树官方的 brainco_hand_service（串口 → DDS）。
#                            指令经 ROBOT_IFACE 那根网线用 DDS 发，机器人上不用再装别的。left / right = 装的是哪只手
#   两个都不设                灵巧手的 USB 转接器直接插在跑程序的这台电脑上；REVO2_PORT 可以指定串口
#                            （macOS 一般是 /dev/tty.usbserial-xxx，Linux 是 /dev/ttyUSB0），留空 = SDK 自动检测所有串口
# 这几项在 import 时读：入口程序要先 load_dotenv 再 import 本模块（rps_game.py、robot_view/__main__.py、检查脚本都是这样）
HOST = os.getenv("REVO2_HOST", "").strip()
DDS = os.getenv("REVO2_DDS", "").strip().lower()
PORT = os.getenv("REVO2_PORT", "").strip()
if DDS not in ("", "left", "right"):
    raise SystemExit(f".env 里 REVO2_DDS 只能是 left 或 right（装的是哪只手），当前 {DDS!r}")
DEFAULT_BRIDGE_PORT = 8015

# ---- 手指速度（归一化 1～1000）----
# 1000 = 各手指自己的最大速度。灵巧手文档里的默认最大速度：拇指尖部 145°/s、拇指根部 150°/s、四指 130°/s。
#
# SAFE_SPEED  除了"出拳"以外的所有动作都用它：第一次上真手的检查、启动时摆预备姿势、收回预备姿势、退出时张开。
#             190 → 最快的关节（拇指根部）28.5°/s ≈ 0.50 rad/s，四指约 0.43 rad/s，
#             也就是实体机器人安全规则给"没标定过的机器人"的默认上限（≤ 0.50 rad/s）
# SPEED       出拳。这个游戏要的就是反应快（明确的要求），所以用最大速度：四指约 2.3 rad/s，超过安全规则默认的 1.0 rad/s 上限。
#             几个手势在真手上用 SAFE_SPEED 验证过（checks/check_revo2_hand.py）之前，不要让手用这个速度动
SAFE_SPEED = 190
SPEED = 1000

# 各个手势的手指位置：0 = 完全张开，1000 = 完全弯曲（SDK 的归一化单位）。
# 6 个数的顺序是灵巧手规定的（电机编号 0～5）：拇指尖部（Flex，屈伸）、拇指根部（Aux，内收 / 外展）、食指、中指、无名指、小指。
#   rock      握拳。用的是官方示例 revo2_ctrl_left.py / revo2_ctrl_right.py 里全速来回摆的那一组：
#             拇指只弯到 400、根部不动，不会挡在四指合拢的路上
#   scissors  同样的拇指，只合无名指和小指
#   ready     预备姿势（没人出拳时摆着）：四指半握。从它到上面任何一个手势，每根手指最多走半程；
#             停在行程中间，不顶着两头的限位，可以一直摆着
# 还没有在真手上试过：先跑 python -m checks.check_revo2_hand（慢速）对着看，摆得不像、手指互相挡就改这里
POSES: dict[str, list[int]] = {
    "rock": [400, 0, 1000, 1000, 1000, 1000],
    "paper": [0, 0, 0, 0, 0, 0],
    "scissors": [400, 0, 0, 0, 1000, 1000],
    "ready": [400, 0, 500, 500, 500, 500],
}

# ---- 停放 ----
# 程序结束 / 出错 / 被中断时，先用 SAFE_SPEED 摆到这个姿势、等到位，再断开。张开：灵巧手上电自检完本来就是张开的
PARK = "paper"
TOLERANCE = 30          # 每根手指离目标不到这么多（满量程 1000）算到位
PARK_TIMEOUT_S = 6.0    # 等停放到位最多等这么久（SAFE_SPEED 下四指走全程约 3.3 s）
