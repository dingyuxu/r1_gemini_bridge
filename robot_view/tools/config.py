"""
各 Tool 的默认参数。参数范围不在这里：角度范围来自 motion/joints.py 的关节软限位，时长范围写在各 tool 文件里。
"""
from __future__ import annotations

# look（转头看）
LOOK_DEFAULT_MOVE_S = 1.5      # 转过去用的时间
LOOK_DEFAULT_HOLD_S = 2.0      # 转到位后保持的时间，之后进入 release，头由运控收回到站姿（正前方）
