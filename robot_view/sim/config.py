"""
本地仿真参数：物理步长、运控替身的 PD 增益、骨盆扶正力矩。

PD 增益和扶正参数照抄参考项目 stand-in 模式里 FSM 811（Start）的默认值（r1_sim/sim/motion_service.py、config.yaml），
在本模型上验证过：静止站立 10 s，骨盆最大倾斜 < 1°（checks/check_sim.py）。
"""
from __future__ import annotations

# 物理步长（秒）。每调用一次 mj_step，仿真时间前进这么多。
# 2 ms = 500 Hz：和宇树 SDK 底层控制周期（control_dt_ = 0.002）一致，也是 MuJoCo 的默认值
TIMESTEP = 0.002

# True：物理线程按墙上时钟节奏跑（仿真 1 秒 = 真实 1 秒）；False：能跑多快跑多快（只适合离线测试）
REALTIME = True

# 运控替身的关节 PD 增益，按关节类别给（类别由关节名判断，见 stand_in.joint_group）。
#   力矩 = kp × (目标角 − 当前角) − kd × 当前角速度
# 腿和腰要撑起全身约 29 kg，所以很硬；手臂、头只扛自重
KP_BY_GROUP = {"leg": 300.0, "waist": 300.0, "arm": 40.0, "head": 20.0}
KD_BY_GROUP = {"leg": 6.0, "waist": 6.0, "arm": 1.5, "head": 1.0}

# 骨盆扶正力矩（"作弊"的部分：真机靠运控调整双腿保持平衡，这里直接对骨盆施加一个虚拟力矩把它扶正）。
#   力矩 = −RIGHTING_KP × 倾斜角 − RIGHTING_KD × 倾斜角速度，再限制在 ±RIGHTING_MAX 以内
# 只扶正横滚和俯仰（不让它倒），不管偏航（允许原地转向）
RIGHTING_KP = 600.0    # N·m / rad
RIGHTING_KD = 40.0     # N·m / (rad/s)
RIGHTING_MAX = 150.0   # N·m
