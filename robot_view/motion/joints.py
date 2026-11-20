"""
13 个 arm_sdk 关节表：动作段里用名字（= 模型里的执行器名，如 head_yaw、left_elbow）指关节，报文里用槽位号。

每个关节一行：名字、槽位、软限位（度）、最高平均角速度（度/秒）、kp / kd。
    软限位   规划时目标角超出就截到限位，并写一条 warning（planner.py）
    限速     一段动作里任何关节的平均角速度超过它，就把这段的 move_s 延长（planner.py）
    kp / kd  写进每一帧报文（arm_sdk.py）；和宇树官方 unitree_sdk2 的
             example/r1/high_level/r1_arm_sdk_dds_example.cpp 里的 KP / KD 表逐项一致（2026-11-18 核对）

方向约定：见文件末尾的 DIRECTION（模型里的方向）和 VERIFIED_ON_ROBOT（真机上核对过的关节）。
    头部 2026-11-18 在真机上用 look 验证过；右臂 5 个关节 2026-11-20 用 jog_joint 验证过；腰和左臂还没核对。

⚠ 腰和手臂的软限位暂时等于模型（assets/r1/R1_sim.xml）里的硬限位，限速暂用原项目 movej 的 1 rad/s。
  自碰撞由 collision.py 逐帧检查（软限位只防关节转过头，不防打到自己）。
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

# 角度为正时关节在模型里怎么动（2026-11-19 由模型的关节轴和站姿下手的位移算出，调试动作 jog_joint 的页面上会显示）。
# 真机上核对过、方向和模型一致的关节记在 VERIFIED_ON_ROBOT（核对方法：jog_joint 小幅转动，对照真机和 3D 孪生视图）
DIRECTION: dict[str, str] = {
    "waist_yaw":            "正 = 上身向左转（从上往下看逆时针）",
    "left_shoulder_pitch":  "正 = 手臂向后摆；负 = 向前、向上抬（约 −90° 是前平举）",
    "left_shoulder_roll":   "正 = 手臂向外侧张开（约 +90° 是侧平举）；负 = 向身体内侧收",
    "left_shoulder_yaw":    "正 = 上臂外旋（前臂往外转）；负 = 内旋（前臂往身体内侧转）",
    "left_elbow":           "正 = 前臂往下摆、手臂伸直（约 +90° 伸直）；负 = 前臂往上抬、弯曲（0° 时前臂水平朝前）",
    "left_wrist_roll":      "绕前臂轴转手腕：从手指往手肘方向看，正 = 逆时针",
    "right_shoulder_pitch": "正 = 手臂向后摆；负 = 向前、向上抬（约 −90° 是前平举）",
    "right_shoulder_roll":  "正 = 手臂向身体内侧收；负 = 向外侧张开（约 −90° 是侧平举）",
    "right_shoulder_yaw":   "正 = 上臂内旋（前臂往身体内侧转）；负 = 外旋（前臂往外转）",
    "right_elbow":          "正 = 前臂往下摆、手臂伸直（约 +90° 伸直）；负 = 前臂往上抬、弯曲（0° 时前臂水平朝前）",
    "right_wrist_roll":     "绕前臂轴转手腕：从手指往手肘方向看，正 = 逆时针",
    "head_pitch":           "正 = 低头；负 = 抬头",
    "head_yaw":             "正 = 向左转；负 = 向右转",
}
VERIFIED_ON_ROBOT: dict[str, str] = {      # 关节名 → 核对日期
    "head_pitch": "2026-11-18",
    "head_yaw": "2026-11-18",
    # 右臂：jog_joint 在真机上逐个转动，真机和 3D 孪生视图方向一致（计划 #3–#23，tmp/action_plans/20261120-15*）
    "right_shoulder_pitch": "2026-11-20",
    "right_shoulder_roll": "2026-11-20",
    "right_shoulder_yaw": "2026-11-20",
    "right_elbow": "2026-11-20",
    "right_wrist_roll": "2026-11-20",
}
    