"""
初始姿势：把 R1 摆成真机站立姿势，并让脚刚好落在地面上。静态显示和仿真复位都用它。

    mj_resetData           qpos = qpos0：骨盆离地 0.74 m、26 个关节 0 rad（零位），速度、力全部清零
       │
    write_joint_angles     按槽位写入 config.STAND_POSE（只改 qpos 数组，不做计算）
       │
    mj_forward             按新 qpos 算出各 body / 几何体在世界里的位置
       │
    lowest_point_z         屈膝后脚比零位时高了几毫米：找身上碰撞体的最低点
       │
    qpos[2] -= 最低点      骨盆整体下移，让最低点刚好贴地（z = 0），再 mj_forward 一次

只摆姿势、不跑物理。仿真从这个状态开始 mj_step，脚一开始就踩在地上，不会掉下来或陷进去。
"""
from __future__ import annotations

import mujoco
import numpy as np

from . import config
from .model import R1Model


def stand_pose_by_slot() -> np.ndarray:
    """config.STAND_POSE（{槽位: 角度}）展开成 35 个槽位的数组，没列出的槽位为 0。"""
    q = np.zeros(config.NUM_MOTOR_SLOTS)
    for slot, angle in config.STAND_POSE.items():
        q[slot] = angle
    return q


def lowest_point_z(model: mujoco.MjModel, data: mujoco.MjData) -> float:
    """
    机器人身上所有碰撞体（参与接触的几何体，也就是会"踩到地"的那些）最低点的高度。
    用每个几何体的包围盒估算：中心的世界坐标 − 包围盒在竖直方向上的半高。调用前要先 mj_forward。
    R1 的最低点是脚底的小球（每只脚 4 个，半径 1 cm）。
    """
    lowest = np.inf
    for g in range(model.ngeom):
        if model.geom_bodyid[g] == 0 or not (model.geom_contype[g] or model.geom_conaffinity[g]):
            continue   # 跳过地板（挂在 world 上）和只用于显示的几何体
        center_local, half = model.geom_aabb[g, :3], model.geom_aabb[g, 3:]
        rot = data.geom_xmat[g].reshape(3, 3)
        center_z = data.geom_xpos[g, 2] + rot[2] @ center_local
        lowest = min(lowest, center_z - np.abs(rot[2]) @ half)
    return float(lowest)


def place_standing(r1: R1Model, data: mujoco.MjData) -> float:
    """把 data 重置成"站姿 + 贴地"。返回骨盆下移了多少米。"""
    mujoco.mj_resetData(r1.model, data)
    r1.write_joint_angles(data, stand_pose_by_slot())
    mujoco.mj_forward(r1.model, data)
    gap = lowest_point_z(r1.model, data)
    data.qpos[2] -= gap
    mujoco.mj_forward(r1.model, data)
    return gap
