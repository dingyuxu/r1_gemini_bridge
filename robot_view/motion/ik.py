"""
指向 IK（逆运动学）：给一个方向（相对机器人上身：方位角、仰角），算出一只手臂指向那里的 4 个关节角
（肩 pitch / roll / yaw、肘；腕 roll 只转手掌朝向、不影响指向，保持不动）。

"指向"的定义：
    手（前臂 + 手，模型里的 wrist_roll_link）的轴线（它的局部 x 轴，从手肘指向手尖）对准目标方向，
    并且手尖落在"从肩膀出发、沿目标方向"的那条射线上——手臂沿着这个方向伸出去，看起来才像在指。
    方向用上身（torso_link）坐标系：方位角 0 = 正前方，正 = 向左，负 = 向右；仰角 0 = 水平，正 = 向上。

怎么算（数值 IK，生成计划时算一次，不是实时控制）：
    目标函数（都希望为 0）：
        e_ray  = 手尖到射线的垂直距离（3 维，实际 2 个自由度）
        e_axis = 手的轴线 × 目标方向（叉积，夹角越小越接近 0）
        e_nat  = 小权重地把关节拉向"自然姿态"（肘接近伸直、肩 yaw 接近 0）——4 个关节对 4 个约束，
                 解常常不唯一，这一项负责在多个解里偏向自然、好看的那个，也让相邻方向的解连续
    每步用 MuJoCo 雅可比做阻尼最小二乘（Levenberg–Marquardt），关节限位内截断，每步最多转 STEP_MAX
    （防止一步跨过限位翻到另一侧）。
    从几个不同的初始姿态各算一次（当前姿态、前平举、斜上举、侧平举…），不同初始姿态可能落到不同的解。

挑哪个解：只要指向误差 ≤ MAX_ERR_DEG 的；按 "误差 + 离自然姿态多远 + 离当前姿态多远 + 离关节极限多近" 排序，越小越好。
是否会打到自己不在这里判断：调用方（tools/point.py）按顺序把候选解交给自碰撞检查，第一个通过的才用。

用法:
    ik = PointIK(r1)
    for cand in ik.solve("right", azimuth_deg=-45, elevation_deg=10, q35=当前 35 个关节角):
        cand.q          # {关节名: 弧度}
        cand.err_deg    # 指向误差
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import mujoco
import numpy as np

from . import config
from .joints import BY_NAME

ARM_JOINTS = ("shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow")
# 初始姿态（度，左臂写法，右臂 roll / yaw 取反）：pitch, roll, yaw, elbow。"current" = 当前实测姿态
SEEDS_LEFT = {
    "前平举": (-90.0, 0.0, 0.0, 90.0),
    "斜上举": (-130.0, 20.0, 0.0, 90.0),
    "侧平举": (-10.0, 80.0, 0.0, 90.0),
    "前下方": (-45.0, 10.0, 0.0, 90.0),
    "斜前方": (-80.0, 40.0, 0.0, 90.0),
}
NATURAL_LEFT = {"shoulder_yaw": 0.0, "elbow": 90.0}      # 自然姿态（度）：只约束这两个，pitch / roll 由方向决定
_MIRROR = {"shoulder_pitch": 1, "shoulder_roll": -1, "shoulder_yaw": -1, "elbow": 1}
TIP_LOCAL = np.array([0.15, 0.0, 0.0])                    # 手尖：wrist_roll_link 局部 x 方向 0.15 m（模型手部网格的末端）


@dataclass
class Candidate:
    seed: str
    q: dict[str, float]          # 关节名 → 弧度（4 个）
    err_deg: float               # 手的轴线和目标方向的夹角
    ray_cm: float                # 手尖离射线的垂直距离
    score: float                 # 越小越好


def direction(azimuth_deg: float, elevation_deg: float) -> np.ndarray:
    """上身坐标系下的单位方向向量（x 前、y 左、z 上）。"""
    az, el = math.radians(azimuth_deg), math.radians(elevation_deg)
    return np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)])


class PointIK:
    def __init__(self, r1):
        self.r1 = r1
        self.m = r1.model
        self.d = mujoco.MjData(self.m)

    def _body(self, name: str) -> int:
        return mujoco.mj_name2id(self.m, mujoco.mjtObj.mjOBJ_BODY, name)

    def solve(self, side: str, azimuth_deg: float, elevation_deg: float, q35) -> list[Candidate]:
        """返回指向误差 ≤ MAX_ERR_DEG 的候选解，按 score 从好到差排；一个都没有时返回空列表。"""
        if side not in ("left", "right"):
            raise ValueError(f"side 只能是 left / right，收到 {side!r}")
        m, d = self.m, self.d
        names = [f"{side}_{j}" for j in ARM_JOINTS]
        slots = [BY_NAME[n].slot for n in names]
        dofs = [int(m.jnt_dofadr[self.r1.slots[s].joint_id]) for s in slots]
        margin = math.radians(config.IK_LIMIT_MARGIN_DEG)
        lo = np.array([math.radians(BY_NAME[n].limit_deg[0]) for n in names]) + margin
        hi = np.array([math.radians(BY_NAME[n].limit_deg[1]) for n in names]) - margin
        sign = np.array([1.0 if side == "left" else _MIRROR[j] for j in ARM_JOINTS])
        nat_idx = [ARM_JOINTS.index(j) for j in NATURAL_LEFT]
        nat_val = np.array([math.radians(NATURAL_LEFT[j]) * sign[ARM_JOINTS.index(j)] for j in NATURAL_LEFT])
        hand, torso, shoulder = self._body(f"{side}_wrist_roll_link"), self._body("torso_link"), self._body(f"{side}_shoulder_pitch_link")
        base = np.asarray(q35, dtype=float).copy()
        q_now = base[slots].copy()
        seeds = {"当前姿态": q_now}
        for name, deg in SEEDS_LEFT.items():
            seeds[name] = np.clip(np.radians(deg) * sign, lo, hi)
        dir_t = direction(azimuth_deg, elevation_deg)
        jp, jr = np.zeros((3, m.nv)), np.zeros((3, m.nv))
        w_axis, w_nat, damp = config.IK_W_AXIS, config.IK_W_NATURAL, config.IK_DAMPING

        def set_arm(q: np.ndarray) -> None:
            full = base.copy()
            full[slots] = q
            d.qpos[:] = m.qpos0
            self.r1.write_joint_angles(d, full)
            mujoco.mj_kinematics(m, d)
            mujoco.mj_comPos(m, d)

        def errors(q: np.ndarray):
            set_arm(q)
            dirw = d.xmat[torso].reshape(3, 3) @ dir_t
            R = d.xmat[hand].reshape(3, 3)
            tip = d.xpos[hand] + R @ TIP_LOCAL
            r = tip - d.xpos[shoulder]
            P = np.eye(3) - np.outer(dirw, dirw)
            return dirw, R[:, 0], tip, r, P

        out: list[Candidate] = []
        for seed_name, q0 in seeds.items():
            q = q0.copy()
            for _ in range(config.IK_ITERS):
                dirw, ax, tip, r, P = errors(q)
                mujoco.mj_jac(m, d, jp, jr, tip, hand)
                Jp, Jr = jp[:, dofs], jr[:, dofs]
                # 垂直距离：希望 P·r 的变化 = −P·r（手尖回到射线上），雅可比 P·Jp
                # 轴线：角速度取 ω = ax × dir 就是把轴线转向目标方向，所以 Jr·dq = cross(ax, dir)
                # 自然姿态：小权重把 yaw / 肘拉向自然值
                e = np.concatenate([-P @ r, w_axis * np.cross(ax, dirw), w_nat * (nat_val - q[nat_idx])])
                J_nat = np.zeros((len(nat_idx), 4))
                J_nat[np.arange(len(nat_idx)), nat_idx] = w_nat
                J = np.vstack([P @ Jp, w_axis * Jr, J_nat])
                dq = np.linalg.solve(J.T @ J + damp * np.eye(4), J.T @ e)
                n = np.linalg.norm(dq)
                if n > config.IK_STEP_MAX:
                    dq *= config.IK_STEP_MAX / n
                q = np.clip(q + dq, lo, hi)
                if n < 1e-4:                  # 已经收敛
                    break
            dirw, ax, tip, r, P = errors(q)
            err = math.degrees(math.acos(max(-1.0, min(1.0, float(ax @ dirw)))))
            if err > config.IK_MAX_ERR_DEG or float(r @ dirw) <= 0:      # 指偏了，或者手在肩膀后面
                continue
            ray = float(np.linalg.norm(P @ r))
            # 离关节极限不到 IK_NEAR_LIMIT_DEG 的部分按比例罚分：贴着极限的姿态（比如肩 pitch −177° 从头顶绕过去）别扭，
            # 而且同一个方向往往还有一个离极限远的解（比如侧平举）
            near = math.radians(config.IK_NEAR_LIMIT_DEG)
            room = np.minimum(q - lo, hi - q)
            limit_pen = float(np.sum(np.clip((near - room) / near, 0.0, 1.0)))
            score = (err / config.IK_MAX_ERR_DEG
                     + config.IK_SCORE_NATURAL * float(np.linalg.norm(q[nat_idx] - nat_val))
                     + config.IK_SCORE_MOVE * float(np.linalg.norm(q - q_now))
                     + config.IK_SCORE_LIMIT * limit_pen)
            out.append(Candidate(seed_name, {n: float(v) for n, v in zip(names, q)}, round(err, 2), round(ray * 100, 2), score))
        # 不同初始姿态常常收敛到同一个解，去重（4 个关节都差 < 2° 算同一个）
        out.sort(key=lambda c: c.score)
        uniq: list[Candidate] = []
        for c in out:
            v = np.array(list(c.q.values()))
            if all(np.max(np.abs(v - np.array(list(u.q.values())))) > math.radians(2) for u in uniq):
                uniq.append(c)
        return uniq
