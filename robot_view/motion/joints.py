"""
13 个 arm_sdk 关节表：动作段里用名字（= 模型里的执行器名，如 head_yaw、left_elbow）指关节，报文里用槽位号。

每个关节一行：名字、槽位、软限位（度）、最高平均角速度（度/秒）、kp / kd。
    软限位   规划时目标角超出就截到限位，并写一条 warning（planner.py）
    限速     一段动作里任何关节的平均角速度超过它，就把这段的 move_s 延长（planner.py）
    kp / kd  写进每一帧报文（arm_sdk.py）；和宇树官方 unitree_sdk2 的
             example/r1/high_level/r1_arm_sdk_dds_example.cpp 里的 KP / KD 表逐项一致（2026-11-18 核对）

方向约定（看模型，2026-11-18 在真机上用 look 验证过头部）：
    head_yaw   正 = 向左转，负 = 向右转
    head_pitch 正 = 低头，  负 = 抬头

⚠ 腰和手臂的软限位暂时等于模型（assets/r1/R1_sim.xml）里的硬限位，限速暂用原项目 movej 的 1 rad/s。
  加手臂动作前要先在真机上核对每个关节的方向和安全范围，再把这里收紧。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Joint:
    name: str                          # 模型里的执行器名，动作段 targets 的键
    slot: int                          # LowCmd_.motor_cmd 下标
    limit_deg: tuple[float, float]     # 软限位（下限, 上限），度
    max_speed_deg_s: float             # 最高平均角速度，度/秒
    kp: float
    kd: float


_ARM_SPEED = 57.3     # 度/秒 = 1 rad/s，原项目 real_robot.safety.max_rate（movej 的 max_vel，同官方示例）
HEAD_SPEED = 60.0     # 头转动的最高平均角速度；给的时长太短会被自动延长

JOINTS: tuple[Joint, ...] = (
    #      名字                    槽位  软限位（度）            限速         kp    kd
    Joint("waist_yaw",             13, (-150.0, 150.0),      _ARM_SPEED, 50.0, 3.0),
    Joint("left_shoulder_pitch",   15, (-180.0, 120.0),      _ARM_SPEED, 50.0, 2.0),
    Joint("left_shoulder_roll",    16, (-13.0, 142.0),       _ARM_SPEED, 50.0, 2.0),
    Joint("left_shoulder_yaw",     17, (-110.0, 110.0),      _ARM_SPEED, 40.0, 2.0),
    Joint("left_elbow",            18, (-55.9, 125.2),       _ARM_SPEED, 40.0, 2.0),
    Joint("left_wrist_roll",       19, (-110.0, 110.0),      _ARM_SPEED, 30.0, 2.0),
    Joint("right_shoulder_pitch",  22, (-180.0, 120.0),      _ARM_SPEED, 50.0, 2.0),
    Joint("right_shoulder_roll",   23, (-142.0, 13.0),       _ARM_SPEED, 50.0, 2.0),
    Joint("right_shoulder_yaw",    24, (-110.0, 110.0),      _ARM_SPEED, 40.0, 2.0),
    Joint("right_elbow",           25, (-55.9, 125.2),       _ARM_SPEED, 40.0, 2.0),
    Joint("right_wrist_roll",      26, (-110.0, 110.0),      _ARM_SPEED, 30.0, 2.0),
    # 头：比模型硬限位（俯仰 ±36°、偏航 ±115°）收一点，取参考项目 look 工具的值
    Joint("head_pitch",            29, (-31.5, 31.5),        HEAD_SPEED, 15.0, 1.0),
    Joint("head_yaw",              30, (-86.0, 86.0),        HEAD_SPEED, 15.0, 1.0),
)

BY_NAME: dict[str, Joint] = {j.name: j for j in JOINTS}
BY_SLOT: dict[int, Joint] = {j.slot: j for j in JOINTS}

# 13 个 arm_sdk 关节的槽位：腰偏航、左臂 5、右臂 5、头俯仰、头偏航（= 官方 r1_pub.h 的 ArmSdk::JOINTS）
ARM_SDK_SLOTS: tuple[int, ...] = tuple(j.slot for j in JOINTS)
HEAD_PITCH, HEAD_YAW = BY_NAME["head_pitch"].slot, BY_NAME["head_yaw"].slot
