"""
rt/arm_sdk 报文：上半身动作"一帧"长什么样。规划（look.py）按这个格式生成帧，发送（manager.py）把帧里的 msg 原样送出，
接收端按这个格式解读：仿真里是 robot_view/sim/stand_in.py，真机上是宇树运控。两种模式用同一个定义，
所以审核页面上看到的、计划文件里存的，就是接收端实际收到的。

真机上，FSM 811 的运控一直在控制全身；用户程序以 100 Hz 往 DDS 话题 rt/arm_sdk 发 unitree_hg::msg::dds_::LowCmd_，
接管上半身 13 个关节，接管多少由权重 w = mode_pr / 100 决定（0 = 运控全权，1 = 完全按报文）。

一帧 = 序号 / 时间 / 阶段（只为审核方便，不发送）+ msg（完整的 LowCmd_，一个字段都不省略）：

    {
      "seq": 37, "t": 0.37, "phase": "move",
      "msg": {                                         ← 发送的就是这一整块，和 IDL 一一对应
        "mode_pr": 100,                                  uint8    权重 × 100
        "mode_machine": 0,                               uint8
        "motor_cmd": [                                   MotorCmd_[35]，下标就是槽位号
          {"mode": 1, "q": 0.0, "dq": 0.0, "tau": 0.0, "kp": 0.0, "kd": 0.0, "reserve": 0},   槽位 0（腿，arm_sdk 不用）
          ...
          {"mode": 1, "q": -0.12, "dq": 0.0, "tau": 0.0, "kp": 15.0, "kd": 1.0, "reserve": 0}, 槽位 29 头俯仰
          ...
        ],
        "reserve": [0, 0, 0, 0],                         uint32[4]
        "crc": 0                                         uint32
      }
    }

各字段怎么填，照原项目的发布端（r1_sim/robot/real_robot.py、sim/sdk2_bridge.py 的 publish_arm_sdk）：
    - 35 个槽位的 mode = config.ARM_SDK_MOTOR_MODE（现在是 1，照原项目：建消息时 for mc in msg.motor_cmd: mc.mode = 1）
    - 13 个 arm_sdk 槽位：q = 目标角，kp / kd = config.ARM_SDK_GAINS，dq = tau = 0
    - 其余 22 个槽位：q / dq / tau / kp / kd 全 0（arm_sdk 只认 13 个关节，其余被忽略）
    - mode_pr = round(权重 × 100)；mode_machine、reserve、crc 都是 0（R1 的 ArmSdk 不计算 CRC）
    - 浮点字段在 IDL 里是 float32，这里存的就是转成 float32 之后的值，写进 DDS 消息时不会再变

和宇树官方的对照（unitree_sdk2 C++ 源码，2026-11-18 从 GitHub main 分支核对）：
    include/unitree/dds_wrapper/robots/r1/r1_pub.h   ArmSdk：话题 rt/arm_sdk、类型 unitree_hg LowCmd_、
        weight(coe) 写 mode_pr = clamp(int(coe × 100), 0, 100)、13 个关节就是 ARM_SDK_SLOTS；不算 CRC
    example/r1/high_level/r1_arm_sdk_dds_example.cpp  enable() 权重一步到 1 + 每个关节 q = 实测角度 + 写增益；
        movej() 每 10 ms 一帧线性插值；release() 权重 1 → 0 线性 1 s 且持续发布；dq = tau = 0；KP / KD 表 = config.ARM_SDK_GAINS
    两处和官方示例不同、照原项目：mode 官方示例不设置（默认 0），原项目设 1；mode_pr 官方截断取整，原项目四舍五入。
    G1 / H2 的官方 Python 示例把权重写在 motor_cmd[未用槽位].q 并计算 CRC，那是别的机型，R1 不是这样。

为什么只动头也要填 13 个关节：权重对 13 个关节一起生效，不动的关节如果 kp=kd=0，会在 w=1 时变成"不出力"而垂下来。
"""
from __future__ import annotations

import numpy as np

from . import config

# 13 个 arm_sdk 关节的槽位：腰偏航、左臂 5、右臂 5、头俯仰、头偏航（= 官方 r1_pub.h 的 ArmSdk::JOINTS）
ARM_SDK_SLOTS: tuple[int, ...] = (13, 15, 16, 17, 18, 19, 22, 23, 24, 25, 26, 29, 30)
HEAD_PITCH, HEAD_YAW = 29, 30
NUM_MOTOR_CMD = 35          # unitree_hg LowCmd_.motor_cmd 的长度


def f32(x: float) -> float:
    """转成 float32 再转回 Python float：和写进 DDS 消息后的值完全相同（加 0.0 把 -0.0 变成 0.0）。"""
    return float(np.float32(x)) + 0.0


def make_lowcmd(weight: float, q_by_slot: dict[int, float]) -> dict:
    """
    组一条完整的 unitree_hg LowCmd_（dict 形式，字段和 IDL 一一对应）。
    q_by_slot 必须给全 13 个 arm_sdk 槽位的目标角（弧度）。
    """
    missing = set(ARM_SDK_SLOTS) - set(q_by_slot)
    if missing:
        raise ValueError(f"一帧报文必须给全 13 个上半身关节，缺槽位 {sorted(missing)}")
    motor_cmd = []
    for slot in range(NUM_MOTOR_CMD):
        if slot in config.ARM_SDK_GAINS:
            kp, kd = config.ARM_SDK_GAINS[slot]
            q = q_by_slot[slot]
        else:
            q = kp = kd = 0.0
        motor_cmd.append({"mode": config.ARM_SDK_MOTOR_MODE, "q": f32(q), "dq": 0.0, "tau": 0.0,
                          "kp": f32(kp), "kd": f32(kd), "reserve": 0})
    return {
        "mode_pr": int(max(0, min(100, round(weight * 100)))),
        "mode_machine": 0,
        "motor_cmd": motor_cmd,
        "reserve": [0, 0, 0, 0],
        "crc": 0,
    }


def make_frame(seq: int, t: float, phase: str, weight: float, q_by_slot: dict[int, float]) -> dict:
    """一帧 = 审核用的元数据（seq / t / phase，不发送）+ msg（要发送的完整 LowCmd_）。"""
    return {"seq": seq, "t": round(t, 4), "phase": phase, "msg": make_lowcmd(weight, q_by_slot)}


def msg_q(msg: dict) -> dict[int, float]:
    """从一条 LowCmd_ 里取出 13 个 arm_sdk 槽位的目标角。"""
    return {s: msg["motor_cmd"][s]["q"] for s in ARM_SDK_SLOTS}
