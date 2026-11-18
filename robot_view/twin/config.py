"""
数字孪生参数：真机状态订阅（rt/lowstate）、动作发送话题（rt/arm_sdk）、发送期间的安全检查阈值。
网卡用 .env 的 ROBOT_IFACE（和 voice_chat.py 一样）。
"""
from __future__ import annotations

# ---- 真机状态（state.py）----
# 真机运控以几百 Hz 发布的底层状态话题，类型 unitree_hg::msg::dds_::LowState_（35 个 motor_state + IMU）
TOPIC_LOWSTATE = "rt/lowstate"

# DDS 域。真机固定是 0；检查脚本做回环测试时会传别的值，和真机隔开
DOMAIN_ID = 0

# DDS 订阅者的接收队列深度（条）。只关心最新一条，小一点就行
DDS_QUEUE_DEPTH = 10

# 多久没收到新的 rt/lowstate 就认为"状态不新鲜"（秒）。真机正常约 500 Hz，0.2 s 没消息说明断线 / 机器人没开
STALE_S = 0.2

# ---- 动作发送（sender.py）----
# 动作报文发布到这个话题，类型 unitree_hg::msg::dds_::LowCmd_（官方 R1 ArmSdk 的默认话题）。
# 孪生模式下这是本程序唯一发布的话题；不发 rt/lowcmd，也不调 LocoClient / MotionSwitcher 等 RPC
TOPIC_ARM_SDK = "rt/arm_sdk"

# ---- 发送期间的安全检查（robot.py 的 check_safe）----
# 跟踪误差看门狗：权重 ≥ TRACK_MIN_MODE_PR 时，任一上半身关节"最后发出的指令角"和"真机实测角"
# 相差超过 TRACK_ERR_DEG 并持续 TRACK_ERR_S 秒，就判定真机没跟上（被挡住 / 碰到东西 / 姿势差太大），
# 中止并平滑释放。取参考项目真机发送端的默认值（0.35 rad ≈ 20°，0.5 s）
TRACK_ERR_DEG = 20.0
TRACK_ERR_S = 0.5
TRACK_MIN_MODE_PR = 90
