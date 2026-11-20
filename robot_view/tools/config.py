"""
各 Tool 的默认参数。参数范围不在这里：角度范围来自 motion/joints.py 的关节软限位，时长范围写在各 tool 文件里。
"""
from __future__ import annotations

# look（转头看）
LOOK_DEFAULT_MOVE_S = 1.5      # 转过去用的时间
LOOK_DEFAULT_HOLD_S = 2.0      # 转到位后保持的时间，之后进入 release，头由运控收回到站姿（正前方）

# jog_joint（调试：单关节小幅转动，用来在真机上核对关节方向）
JOG_MAX_DELTA_DEG = 15.0       # 一次最多转多少度（相对当前实测角度）；超出直接拒绝
JOG_DEFAULT_DELTA_DEG = 10.0
JOG_DEFAULT_JOINT = "right_shoulder_pitch"
JOG_DEFAULT_MOVE_S = 1.5       # 10° 用 1.5 s，约 7°/s，很慢
JOG_DEFAULT_HOLD_S = 1.0       # 到位后停 1 s，方便对照真机和 3D 视图，之后 1 s 交还运控
