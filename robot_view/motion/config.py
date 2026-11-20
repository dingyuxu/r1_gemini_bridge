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
