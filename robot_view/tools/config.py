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

# point_right（右手指向）
POINT_AZIMUTH_RANGE = (-90.0, 20.0)     # 方位角（度）：0 = 正前方，负 = 向右；向左再多右手要横过身体
POINT_ELEVATION_RANGE = (-20.0, 45.0)   # 仰角（度）：0 = 水平，正 = 向上；再高上臂靠近头
POINT_DEFAULT_MOVE_S = 5.0              # 抬手用的时间（大动作会按手臂限速自动延长）
POINT_DEFAULT_HOLD_S = 2.0              # 指着停多久

# point_at（右手指向画面里的物体；方向范围和 hold 默认值同 point_right）
POINT_AT_MOVE_S = 5.0                   # 抬手用的时间，固定（不给模型调）：慢一点，旁边的人看得清、也不吓人
POINT_AT_DISTANCE_RANGE = (0.2, 20.0)   # 物体离相机的距离（米）：模型估的，超范围截断 + warning
POINT_AT_MIN_REACH_M = 0.6              # 物体离右肩至少这么远：手臂伸直时肩到手尖约 0.47 m，再近手会碰到它
