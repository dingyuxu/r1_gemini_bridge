"""
轨迹和报文的参数（仿真和孪生两种模式共用）。各关节的软限位、限速、增益在 joints.py。
"""
from __future__ import annotations

# 报文频率（帧/秒）。官方 arm_sdk 示例每 10 ms 发一帧（100 Hz），发送时按墙上时钟这个节奏一帧一帧送出
FRAME_HZ = 100

# release 阶段：权重从 1 线性降到 0 用的时间（秒），官方 release() 是 1 s；最后一帧权重正好是 0，把控制权完整交还运控。
# 中止时的平滑释放（execution/manager.py）也用这个时长
RELEASE_S = 1.0

# 报文里 35 个 motor_cmd[].mode 填什么（和权重 mode_pr 是两个不同的字段）：
#   1 = 照原项目（r1_sim/robot/real_robot.py 建消息时给 35 个槽位都设 1）。原项目这样发到真机 R1 实际跑通过，所以用 1
#   0 = 宇树官方 arm_sdk 示例的写法（R1 C++、G1 / H2 Python 示例都不设置 mode，保持默认 0），在这台机器上没试过
ARM_SDK_MOTOR_MODE = 1

# 自碰撞检查（collision.py）：每个计划存盘前逐帧检查手臂和身体其它部位的间隙
MIN_CLEARANCE_M = 0.02       # 至少留 2 cm（部件网格凸包之间的距离，凸包比真实外形大，偏保守）
CLEARANCE_SLACK_M = 0.005    # 起始姿态本来就比上面近时：允许保持，但最多再靠近 5 mm
ABORT_CHECK_EVERY = 20       # 每隔多少帧检查一次"从这里中止"的释放路径（20 帧 = 0.2 s）
PATH_STEP_DEG = 1.5          # 路径上采样的间隔：每个关节每 1.5° 至少一个姿态（中止路径、以及跨度大的相邻两帧之间）
CLEARANCE_DISTMAX_M = 0.10   # 间隙超过 10 cm 就不细算了（只关心近的），报告里按 10 cm 记

# 指向 IK（ik.py）
IK_MAX_ERR_DEG = 5.0         # 手的轴线和目标方向夹角超过这么多就不算解
IK_LIMIT_MARGIN_DEG = 3.0    # IK 解离关节软限位至少留这么多（贴着极限的姿态别扭，也容易被截断）
IK_ITERS = 300               # 每个初始姿态最多迭代多少步（每步约 5 µs）
IK_STEP_MAX = 0.1            # 每步关节最多变化多少（弧度，所有关节合起来的范数）
IK_DAMPING = 1e-3            # 阻尼最小二乘的阻尼
IK_W_AXIS = 3.0              # 轴线误差相对"手尖离射线距离（米）"的权重：指得准优先，手尖离射线几厘米只影响好不好看
IK_W_NATURAL = 0.05          # 拉向自然姿态（肘伸直、肩 yaw 0）的权重，小，只在多解时起作用
IK_SCORE_NATURAL = 0.3       # 挑解：每偏离自然姿态 1 弧度加多少分
IK_SCORE_MOVE = 0.2          # 挑解：离当前姿态每 1 弧度加多少分（就近，少绕路）
IK_NEAR_LIMIT_DEG = 30.0     # 挑解：关节离软限位不到这么多度时开始罚分，贴到极限时每个关节加满 IK_SCORE_LIMIT
IK_SCORE_LIMIT = 1.0
