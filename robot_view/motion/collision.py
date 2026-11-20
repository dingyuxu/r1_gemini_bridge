"""
自碰撞检查：一个计划存盘之前，用 MuJoCo 模型逐帧算手臂和身体其它部位（躯干、腰、骨盆、头、腿、另一只手臂）的最小间隙，
太近就拒绝这个计划（plan_tool 抛 ValueError，网页 / LLM 收到原因）。

检查的是机器人实际会走的姿态，不只是报文里的目标角：
    arm_sdk 的权重 w 把我们的目标和运控自己的姿态按比例混合，所以每一帧机器人大致在
        q_实际 ≈ q_起始 + w × (q_报文 − q_起始)
    q_起始 = 生成计划时实测的姿态，也就是运控一直把手臂保持住的姿态。
    enable / move / hold 时 w = 1，就是报文里的目标；release 时 w 从 1 降到 0，手臂大致沿直线回到起始姿态。
    中途中止也一样：任何时候点中止，权重 1 s 内降到 0，手臂从当时的位置沿直线回到起始姿态。所以每隔 ABORT_CHECK_EVERY 帧，
    把"从这一帧中止回到起始姿态"的路径也检查一遍（单段直线动作不用：这些路径都在已经逐帧查过的那条直线上）。
    采样密度：路径上每个关节每隔不超过 PATH_STEP_DEG 采一个姿态（相邻两帧跨度更大时也在中间补采样），
    两个采样之间手的位移约 1.4 cm，所以漏掉的最坏情况比算出的间隙再近约 0.7 cm——这也算在要留的余量里。

几何：用模型里每个部件网格的凸包。凸包只会比真实外形大，所以算出来的间隙偏保守。
    模型里肩 roll、肘、骨盆没有碰撞体，这里连可视网格一起用，覆盖得更全（脚踝以下不查：手够不到）。
    查哪些部件对：每只手臂会动的三段（上臂 shoulder_yaw_link、肘 elbow_link、前臂 + 手 wrist_roll_link）
    × 除这条手臂自己以外的所有部件。同一条手臂内部不查（关节限位已经限制）。
    只算"相对位置会变"的部件对：两个部件之间的关节链上没有关节在动，间隙就不变，直接用起始值。

判定（每一对部件单独判）：
    要求间隙 ≥ min(MIN_CLEARANCE_M, 起始间隙 − CLEARANCE_SLACK_M)
    起始姿态本来就比 MIN_CLEARANCE_M 近时（真机站姿可能和模型略有差异），允许保持，但不允许再靠近超过 CLEARANCE_SLACK_M。

局限：只管机器人自己，看不到周围的人和东西；模型和真机有误差；运控释放时的真实轨迹不一定是直线。所以要留余量，
发送时还有跟踪误差检查（twin/robot.py：关节被挡住跟不上指令就中止并平滑释放）兜底。

用法:
    checker = SelfCollisionChecker(load_r1())
    report = checker.check(plan["frames"], q_start_35)     # report["ok"] / report["violation"] / report["per_frame_cm"]
"""
from __future__ import annotations

import math
import threading

import mujoco
import numpy as np

from . import config
from .joints import ARM_SDK_SLOTS

SIDES = ("left", "right")
_CHAIN = ("shoulder_pitch_link", "shoulder_roll_link", "shoulder_yaw_link", "elbow_link", "wrist_roll_link")
_MOVING = ("shoulder_yaw_link", "elbow_link", "wrist_roll_link")


class SelfCollisionChecker:
    def __init__(self, r1, scene_xml=None, min_clearance_m: float = config.MIN_CLEARANCE_M,
                 slack_m: float = config.CLEARANCE_SLACK_M):
        """
        r1        : robot_view.model.load_r1() 的结果（模型 + 槽位表），用它的槽位表写关节角
        scene_xml : 同一个模型文件（默认 robot_view/config.SCENE_XML）。这里另外编译一份副本，只用来算距离：
                    副本里把所有几何体都标成可碰撞——MuJoCo 只给参与碰撞的网格建凸包，没有凸包时算距离要逐个顶点找，
                    慢 25–130 倍；距离结果完全一样。副本自己一份 MjData，和仿真 / 网页互不干扰。
        """
        from .. import config as robot_config     # 只为拿模型文件路径

        spec = mujoco.MjSpec.from_file(str(scene_xml or robot_config.SCENE_XML))
        for g in spec.worldbody.find_all(mujoco.mjtObj.mjOBJ_GEOM):
            g.contype, g.conaffinity = 1, 1
        m = spec.compile()
        m0 = r1.model
        if (m.nq, m.nbody, m.ngeom) != (m0.nq, m0.nbody, m0.ngeom) or not np.array_equal(m.jnt_qposadr, m0.jnt_qposadr) \
                or not np.array_equal(m.geom_bodyid, m0.geom_bodyid):
            raise ValueError("碰撞检查用的模型副本和 load_r1() 的模型结构不一致，scene_xml 是不是给错了？")
        self.r1 = r1
        self.m = m
        self.d = mujoco.MjData(m)
        self.min_clearance = float(min_clearance_m)
        self.slack = float(slack_m)
        self._lock = threading.Lock()            # 同时来两个生成请求时，共用的 MjData 要排队
        self._ft = np.zeros(6)

        def body_name(b: int) -> str:
            return mujoco.mj_id2name(m, mujoco.mjtObj.mjOBJ_BODY, b)

        # 每个部件的几何体。同一个部件上可视网格和碰撞体常常是同一个网格（凸包一样），去重只算一次；
        # 脚踝 / 脚掌不查：手够不到膝盖以下
        geoms: dict[int, list[int]] = {}
        seen: set[tuple] = set()
        for g in range(m.ngeom):
            b = int(m.geom_bodyid[g])
            if b == 0 or "ankle" in body_name(b):     # 0 = world（地面）
                continue
            key = (b, int(m.geom_type[g]), int(m.geom_dataid[g]), *np.round(m.geom_size[g], 5),
                   *np.round(m.geom_pos[g], 5), *np.round(m.geom_quat[g], 5))
            if key not in seen:
                seen.add(key)
                geoms.setdefault(b, []).append(g)
        by_name = {body_name(b): b for b in geoms}
        pairs: dict[tuple[int, int], None] = {}
        for side in SIDES:
            chain = {by_name.get(f"{side}_{c}") for c in _CHAIN}
            for part in _MOVING:
                a = by_name.get(f"{side}_{part}")
                if a is None:
                    raise ValueError(f"模型里找不到手臂部件 {side}_{part}，自碰撞检查没法建立")
                for b in geoms:
                    if b not in chain:
                        pairs[tuple(sorted((a, b)))] = None
        self.pairs: list[tuple[int, int]] = list(pairs)
        self.pair_names = [(body_name(a), body_name(b)) for a, b in self.pairs]
        # 展平成几何体对：ga[j] ↔ gb[j] 属于部件对 owner[j]；rsum = 两个包围球半径之和（粗筛用）
        ga, gb, owner = [], [], []
        for i, (a, b) in enumerate(self.pairs):
            for x in geoms[a]:
                for y in geoms[b]:
                    ga.append(x), gb.append(y), owner.append(i)
        self._ga, self._gb, self._owner = np.array(ga), np.array(gb), np.array(owner)
        self._rsum = m.geom_rbound[self._ga] + m.geom_rbound[self._gb]
        # 每一对部件之间的关节链上有哪些关节：链上没有关节在动，这对的间隙就不会变
        self._pair_joints = [self._joints_between(a, b) for a, b in self.pairs]
        self._slot_joint = {s: r1.slots[s].joint_id for s in ARM_SDK_SLOTS}

    # ---------------------------------------------------------------- 内部
    def _joints_between(self, a: int, b: int) -> frozenset[int]:
        m = self.m

        def up(x: int) -> list[int]:
            path = [x]
            while x != 0:
                x = int(m.body_parentid[x])
                path.append(x)
            return path

        pa, pb = up(a), up(b)
        common = set(pa) & set(pb)
        joints: set[int] = set()
        for path in (pa, pb):
            for body in path:
                if body in common:                # 到了最近公共祖先，再往上两边共用，不影响相对位置
                    break
                joints.update(range(m.body_jntadr[body], m.body_jntadr[body] + m.body_jntnum[body]))
        return frozenset(joints)

    def _set_pose(self, q35: np.ndarray) -> None:
        self.d.qpos[:] = self.m.qpos0              # 浮动基座放原点：自碰撞只看相对位置
        self.r1.write_joint_angles(self.d, q35)
        mujoco.mj_kinematics(self.m, self.d)

    def _distances(self, active: np.ndarray, gsel: np.ndarray, out: np.ndarray) -> np.ndarray:
        """
        重算 active 里的部件对（其余保持 out 里的值）。gsel = 属于这些部件对的几何体对下标。
        先用包围球粗筛（numpy 一次算完），只有包围球距离 < CLEARANCE_DISTMAX_M 的才精确算凸包距离；
        超过的按 CLEARANCE_DISTMAX_M 记（只关心近的）。
        """
        dmax = config.CLEARANCE_DISTMAX_M
        gx = self.d.geom_xpos
        sphere = np.linalg.norm(gx[self._ga[gsel]] - gx[self._gb[gsel]], axis=1) - self._rsum[gsel]
        out[active] = dmax
        for j in gsel[sphere < dmax]:
            i = self._owner[j]
            dist = mujoco.mj_geomDistance(self.m, self.d, self._ga[j], self._gb[j], out[i], self._ft)
            if dist < out[i]:
                out[i] = dist
        return out

    # ---------------------------------------------------------------- 对外
    def check(self, frames: list[dict], q_start) -> dict:
        """
        frames  : planner.plan_motion 生成的帧
        q_start : 生成计划时实测的 35 个槽位关节角（腿、腰也要：大腿的位置决定手离大腿多远）
        返回报告（存进计划文件）：
            ok, violation（不通过时的原因）, min_clearance_cm（要求）, start_min_cm, worst（最危险的一处）,
            per_frame_cm（每帧的最小间隙，审核页面画曲线用）, abort_paths_checked
        """
        start = np.asarray(q_start, dtype=float).copy()      # 形状不对时 write_joint_angles 会报错
        slots = np.array(ARM_SDK_SLOTS)
        s0 = start[slots]
        cmds = np.array([[f["msg"]["motor_cmd"][s]["q"] for s in ARM_SDK_SLOTS] for f in frames])
        ws = np.array([f["msg"]["mode_pr"] / 100.0 for f in frames])
        moving = {self._slot_joint[s] for s, col in zip(ARM_SDK_SLOTS, (np.abs(cmds - s0) > 1e-6).T) if col.any()}
        active = np.array([i for i, js in enumerate(self._pair_joints) if js & moving], dtype=int)
        gsel = np.flatnonzero(np.isin(self._owner, active))
        all_pairs = np.arange(len(self.pairs))
        # 所有目标角都在"起始 → 某一点"这条直线上（单段动作）时，任何一帧中止的释放路径都落在这条直线上，
        # 而这条直线已经被 move / release 的逐帧检查覆盖了，不用再单独查
        dq = cmds - s0
        dq[np.abs(dq) < 1e-9] = 0.0                # float32 舍入留下的极小值（避免 macOS 上 numpy 矩阵乘的假警告）
        norms = np.sqrt((dq * dq).sum(axis=1))
        far = int(np.argmax(norms)) if len(dq) else 0
        u = dq[far] / norms[far] if len(dq) and norms[far] > 0 else np.zeros(len(slots))
        proj = (dq * u).sum(axis=1)
        resid = np.sqrt(((dq - proj[:, None] * u) ** 2).sum(axis=1))
        straight = bool(np.all(resid < 1e-6) and np.all(proj > -1e-6))

        with self._lock:
            self._set_pose(start)
            d0 = self._distances(all_pairs, np.arange(len(self._ga)), np.empty(len(self.pairs)))
            limit = np.minimum(self.min_clearance, d0 - self.slack)
            dist = d0.copy()
            worst = {"margin": np.inf}
            last = {"q": None, "min": float(d0.min())}

            def evaluate(arm_q: np.ndarray, where: str, frame: int, phase: str) -> float:
                if last["q"] is None or not np.array_equal(arm_q, last["q"]):   # hold 阶段姿态不变，不重算
                    q = start.copy()
                    q[slots] = arm_q
                    self._set_pose(q)
                    self._distances(active, gsel, dist)
                    last.update(q=arm_q, min=float(dist.min()))
                margin = dist - limit
                i = int(np.argmin(margin))
                if margin[i] < worst["margin"]:
                    worst.update(margin=float(margin[i]), where=where, frame=frame, phase=phase, pair=list(self.pair_names[i]),
                                 clearance_cm=round(float(dist[i]) * 100, 2), limit_cm=round(float(limit[i]) * 100, 2))
                return last["min"]

            step = math.radians(config.PATH_STEP_DEG)
            per_frame = []
            prev = None
            for k, f in enumerate(frames):
                q_k = s0 + ws[k] * (cmds[k] - s0)
                if prev is not None:     # 相邻两帧跨度大于 PATH_STEP_DEG 时在中间补采样（plan_motion 的帧本来就很密，一般用不上）
                    n = int(np.ceil(np.max(np.abs(q_k - prev)) / step))
                    for j in range(1, n):
                        evaluate(prev + (q_k - prev) * j / n, f"第 {k - 1}–{k} 帧之间", k, f["phase"])
                per_frame.append(evaluate(q_k, f"第 {k} 帧（{f['phase']}）", k, f["phase"]))
                prev = q_k
            n_abort = 0
            if len(active) and not straight:
                for k in range(0, len(frames), config.ABORT_CHECK_EVERY):
                    end = ws[k] * (cmds[k] - s0)      # 从第 k 帧中止：姿态从 s0 + end 沿直线回到 s0（两端已查过，查中间）
                    n = int(np.ceil(np.max(np.abs(end)) / step))
                    for j in range(1, n):
                        evaluate(s0 + end * j / n, f"从第 {k} 帧中止时的释放路径上", k, "abort_release")
                    n_abort += 1

        ok = worst["margin"] >= 0 if np.isfinite(worst["margin"]) else True
        report = {
            "ok": bool(ok),
            "min_clearance_cm": round(self.min_clearance * 100, 2),
            "start_min_cm": round(float(d0.min()) * 100, 2),
            "per_frame_cm": [round(v * 100, 1) for v in per_frame],
            "abort_paths_checked": n_abort,
            "abort_paths_note": ("单段直线动作：任何一帧中止的释放路径都在已逐帧检查过的直线上" if straight
                                 else f"每 {config.ABORT_CHECK_EVERY} 帧检查一次中止释放路径，路径上每 {config.PATH_STEP_DEG:g}° 一个采样"),
            "pairs_checked": int(len(active)),
        }
        if np.isfinite(worst["margin"]):
            report["worst"] = {k: v for k, v in worst.items() if k != "margin"}
        if not ok:
            w = report["worst"]
            report["violation"] = (f"自碰撞检查没通过：{w['where']} {w['pair'][0]} ↔ {w['pair'][1]} 间隙 {w['clearance_cm']:.1f} cm，"
                                   f"要求 ≥ {w['limit_cm']:.1f} cm")
        return report
