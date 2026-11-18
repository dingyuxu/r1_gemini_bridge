"""
运控替身：在仿真里扮演真机的运控服务处于 FSM 811（Start）时的样子——机器人自己站在地上，保持站姿和平衡；
并像真机一样接收 rt/arm_sdk 报文，把上半身动作叠加上去。

真机上，811 是运控的"走跑"模式：运控每一刻读 IMU 和关节状态，调整双腿把重心保持在脚上方，
用户程序可以在它之上通过 rt/arm_sdk 叠加上半身动作。真机的运控是宇树的闭源程序，这里只模仿结果，分三部分：

    每个物理步（2 ms），在 mj_step 之前：

    ① 关节 PD（扮演电机驱动板）                       ② 骨盆扶正力矩（"作弊"，代替真正的平衡控制）
       对 26 个真实关节：                               读骨盆的横滚 / 俯仰角和角速度：
         ctrl = kp·(STAND_POSE − q) − kd·dq               τ = −RIGHTING_KP·角度 − RIGHTING_KD·角速度
       写进 data.ctrl → mj_step 时作用在关节上            写进 data.xfrc_applied（施加在骨盆上的外力 / 外力矩）
       超出 ctrlrange 的部分 MuJoCo 自动截掉              真机没有这个力；它让机器人不会倒，但腿的表现不真实

    ③ arm_sdk 叠加（只作用于 13 个上半身关节，消息格式见 robot_view/actions/arm_sdk.py）
       最新收到的一条 LowCmd_ 给出每个关节的 q / dq / kp / kd / tau 和权重 w = mode_pr / 100：
         ctrl = (1 − w) × ①算出的力矩 + w × [kp·(q − 当前角) + kd·(dq − 当前角速度) + tau]
       报文 100 Hz、物理 500 Hz，所以一帧会连续用 5 个物理步，直到下一帧到来（和真机"用最新一帧"一样）
       超过 ARM_SDK_TIMEOUT_S 没收到新帧：w 按 ARM_SDK_FADE_RATE 线性降到 0，控制权回到 ①

所以这个替身只适合测上半身：手臂、头的动作是真的电机 PD + 物理算出来的，腿和平衡不是。
"""
from __future__ import annotations

import math

import mujoco
import numpy as np

from ..actions.arm_sdk import ARM_SDK_SLOTS
from ..model import R1Model
from ..pose import stand_pose_by_slot
from . import config


def joint_group(joint_name: str) -> str:
    """按关节名分类：leg / waist / head / arm（决定用哪组 PD 增益）。"""
    n = joint_name.lower()
    if any(k in n for k in ("hip", "knee", "ankle")):
        return "leg"
    if "waist" in n:
        return "waist"
    if "head" in n:
        return "head"
    return "arm"   # shoulder / elbow / wrist


def roll_pitch_yaw(quat) -> tuple[float, float, float]:
    """MuJoCo 四元数 (w, x, y, z) → 横滚 / 俯仰 / 偏航（弧度，ZYX 顺序）。"""
    w, x, y, z = quat
    roll = math.atan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y))
    pitch = math.asin(max(-1.0, min(1.0, 2 * (w * y - z * x))))
    yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
    return roll, pitch, yaw


class StandIn:
    """FSM 811 的替身。每个物理步调用一次 apply()；receive_arm_sdk() 随时接收上半身报文。"""

    def __init__(self, r1: R1Model):
        m = r1.model
        real = [s for s in r1.slots if not s.placeholder]   # 只控制 26 个真实关节，占位关节不出力
        self.slots = np.array([s.slot for s in real])                                   # 槽位号 = 执行器序号 = ctrl 下标
        self.qpos_adr = np.array([s.qpos_adr for s in real])                           # 关节角在 qpos 里的位置
        self.qvel_adr = np.array([int(m.jnt_dofadr[s.joint_id]) for s in real])        # 角速度在 qvel 里的位置
        self.kp = np.array([config.KP_BY_GROUP[joint_group(s.joint)] for s in real])
        self.kd = np.array([config.KD_BY_GROUP[joint_group(s.joint)] for s in real])
        self.target = stand_pose_by_slot()[self.slots]                                  # 目标角 = 站姿
        # 浮动基座（free joint）挂在骨盆上：qpos[3:7] 是骨盆朝向，qvel[3:6] 是骨盆角速度（骨盆自身坐标系）
        if m.jnt_type[0] != mujoco.mjtJoint.mjJNT_FREE:
            raise RuntimeError("模型第一个关节应是浮动基座（free joint），扶正力矩要用它读骨盆姿态")
        self.base_body = int(m.jnt_bodyid[0])

        # ③ arm_sdk 接收端：13 个上半身槽位在 qpos / qvel 里的位置，以及最新一帧报文的内容
        self.arm_slots = np.array(ARM_SDK_SLOTS)
        self.arm_qpos_adr = np.array([r1.slots[s].qpos_adr for s in ARM_SDK_SLOTS])
        self.arm_qvel_adr = np.array([int(m.jnt_dofadr[r1.slots[s].joint_id]) for s in ARM_SDK_SLOTS])
        self.reset_arm_sdk()

    def reset_arm_sdk(self) -> None:
        """清掉收到过的报文：权重归 0，完全由运控控制。"""
        n = len(ARM_SDK_SLOTS)
        self.arm_q, self.arm_dq = np.zeros(n), np.zeros(n)
        self.arm_kp, self.arm_kd, self.arm_tau = np.zeros(n), np.zeros(n), np.zeros(n)
        self.arm_w_cmd = 0.0          # 最新一帧报文里的权重
        self.arm_w = 0.0              # 实际生效的权重（超时后会衰减）
        self.arm_t = -math.inf        # 收到最新一帧时的仿真时间
        self.arm_count = 0            # 一共收到多少帧

    def receive_arm_sdk(self, msg: dict, sim_time: float) -> None:
        """
        收到一条 rt/arm_sdk 的 LowCmd_（格式见 robot_view/actions/arm_sdk.py）。只存起来，下一个物理步 apply() 时生效。
        和真机一样只认 13 个 arm_sdk 槽位，其余 22 个槽位被忽略。
        """
        mc = msg["motor_cmd"]
        for i, slot in enumerate(ARM_SDK_SLOTS):
            c = mc[slot]
            self.arm_q[i], self.arm_dq[i] = c["q"], c["dq"]
            self.arm_kp[i], self.arm_kd[i], self.arm_tau[i] = c["kp"], c["kd"], c["tau"]
        self.arm_w_cmd = max(0.0, min(1.0, msg["mode_pr"] / 100.0))
        self.arm_t = sim_time
        self.arm_count += 1

    def apply(self, data: mujoco.MjData) -> None:
        """读当前状态，写 data.ctrl（关节力矩）和 data.xfrc_applied（骨盆扶正力矩）。在 mj_step 之前调用。"""
        # ① 关节 PD
        q = data.qpos[self.qpos_adr]
        dq = data.qvel[self.qvel_adr]
        data.ctrl[:] = 0.0
        data.ctrl[self.slots] = self.kp * (self.target - q) - self.kd * dq

        # ② 骨盆扶正力矩。xfrc_applied 不会自动清零，每步都要整行重写
        data.xfrc_applied[self.base_body] = 0.0
        roll, pitch, yaw = roll_pitch_yaw(data.qpos[3:7])
        wx, wy = data.qvel[3], data.qvel[4]
        lim = config.RIGHTING_MAX
        tx = max(-lim, min(lim, -config.RIGHTING_KP * roll - config.RIGHTING_KD * wx))
        ty = max(-lim, min(lim, -config.RIGHTING_KP * pitch - config.RIGHTING_KD * wy))
        # 上面是在"跟着机器人朝向转过 yaw 的坐标系"里算的，xfrc_applied 要世界坐标，所以绕竖直轴转回去
        c, s = math.cos(yaw), math.sin(yaw)
        data.xfrc_applied[self.base_body, 3] = c * tx - s * ty   # 列 3:6 是力矩，0:3 是力
        data.xfrc_applied[self.base_body, 4] = s * tx + c * ty

        # ③ arm_sdk 叠加
        if data.time - self.arm_t <= config.ARM_SDK_TIMEOUT_S:
            self.arm_w = self.arm_w_cmd
        else:   # 报文断了：权重线性衰减到 0
            self.arm_w = max(0.0, self.arm_w - config.ARM_SDK_FADE_RATE * config.TIMESTEP)
        if self.arm_w > 0.0:
            w = self.arm_w
            q = data.qpos[self.arm_qpos_adr]
            dq = data.qvel[self.arm_qvel_adr]
            tau_user = self.arm_kp * (self.arm_q - q) + self.arm_kd * (self.arm_dq - dq) + self.arm_tau
            data.ctrl[self.arm_slots] = (1.0 - w) * data.ctrl[self.arm_slots] + w * tau_user
