"""
point_right（右手指向）：给一个方向（相对机器人上身），右臂伸出去指向那里，停一会儿，再交还运控、手臂放下。

    参数            范围                     超范围
    azimuth_deg     −90° ～ +20°             截到范围内 + warning；0 = 正前方，负 = 向右（−90 = 正右边），正 = 向左
    elevation_deg   −20° ～ +45°             截到范围内 + warning；0 = 水平，正 = 向上，负 = 向下
    move_s          0.5–10 s，默认 2          拒绝；转得太快时 planner 会按手臂限速（约 57°/s）自动延长
    hold_s          0–10 s，默认 2            拒绝；之后 1 s release，运控把手臂收回站姿

范围的来历（2026-11-20 在模型上按 5° 网格扫过 322 个方向，从站姿出发）：
    向左超过 +20°：右手要横过身体；仰角超过 +45°：上臂靠近头。范围内 321 个方向 IK 有解并通过自碰撞检查
    （唯一不行的是 (+20°, +45°)，会返回"指不到"）；指向误差最大 0.15°。

怎么算：
    ① motion/ik.py 的 PointIK 从几个初始姿态求解，得到若干候选（右臂 4 个关节：肩 pitch / roll / yaw、肘），按好坏排序
    ② 依次把候选做成动作段、生成帧、做自碰撞检查（含 release），第一个通过的就用；腕 roll 不动
    ③ 都不通过 / IK 无解 → ValueError，计划不存盘，网页 / LLM 收到原因（"这个方向右手指不到"）
    plan_tool 之后还会对最终的帧再做一次完整的自碰撞检查（和其它 tool 一样）

已知局限（第一版"实时计算 IK"）：手臂伸直时同一个方向有两种摆法（先前举再外展 / 先侧举再前举），
挑解规则在某些方向（约 −80° 方位、高仰角）的两边会选到不同的摆法：相邻两个方向手臂抬起的路径可能看起来不一样。
两种都安全（都过了自碰撞检查），只是不够"可预测"——以后换成预先算好、人工逐个看过的姿态表就能解决。

现在不给 LLM（expose_to_llm=False），只在审核页面手动用；LLM 指东西用 point_at（tools/point_at.py），它和这里共用 solve_direction。
"""
from __future__ import annotations

import math

from ..motion.ik import PointIK
from ..motion.joints import ARM_SDK_SLOTS
from ..motion.planner import Segment, plan_motion
from . import config
from .base import BuildContext, Param, Tool

_IK: dict[int, PointIK] = {}       # 每个模型一个求解器（自己一份 MjData），第一次用时创建


def _solver(r1) -> PointIK:
    if id(r1) not in _IK:
        _IK[id(r1)] = PointIK(r1)
    return _IK[id(r1)]


def solve_direction(az: float, el: float, move_s: float, hold_s: float, ctx: BuildContext,
                    label: str = "") -> list[Segment]:
    """
    右手指向（上身坐标系的）方位角 az、仰角 el：IK 求候选解 → 依次做成动作段、逐帧自碰撞检查 → 第一个通过的。
    point_right 和 point_at 共用。IK 结果写进 ctx.notes（ik_summary 再取出来）；指不到 / 都会碰到身体时抛 ValueError。
    """
    where = f"方位角 {az:+g}°、仰角 {el:+g}°"
    if ctx.checker is None:
        raise ValueError("右手指向需要自碰撞检查器（IK 解要先过自碰撞检查才能用）")
    cands = _solver(ctx.checker.r1).solve("right", az, el, ctx.q35)
    if not cands:
        raise ValueError(f"右手指不到这个方向（{where}）：IK 没有找到误差 ≤ 5° 的解")
    start_q = {s: float(ctx.q35[s]) for s in ARM_SDK_SLOTS}
    reasons = []
    for i, c in enumerate(cands):
        segs = [Segment(targets=dict(c.q), move_s=move_s, hold_s=hold_s, label=label or f"右手指向 {where}")]
        report = ctx.checker.check(plan_motion(start_q, segs)["frames"], ctx.q35)
        if report["ok"]:
            ctx.notes.update(pointing_err_deg=c.err_deg, ik_seed=c.seed, ik_candidates=len(cands), ik_rank=i + 1,
                             joints_deg={n: round(math.degrees(v), 2) for n, v in c.q.items()})
            return segs
        reasons.append(report["violation"])
    raise ValueError(f"右手指不到这个方向（{where}）：IK 有 {len(cands)} 个解，但都会碰到身体。第一个：{reasons[0]}")


def ik_summary(plan: dict, ctx: BuildContext) -> dict:
    """solve_direction 之后计划里\"effective\"的公共部分：IK 误差、关节角、用了第几个解、实际时长。"""
    seg = plan["segments"][0]
    n = ctx.notes
    return {"pointing_err_deg": n.get("pointing_err_deg"), "joints_deg": n.get("joints_deg"),
            "ik": f"第 {n.get('ik_rank')}/{n.get('ik_candidates')} 个解（初始姿态：{n.get('ik_seed')}）",
            "move_s": seg["move_s"], "hold_s": seg["hold_s"], "release_s": plan["release_s"]}


def _build(p: dict, ctx: BuildContext) -> list[Segment]:
    return solve_direction(p["azimuth_deg"], p["elevation_deg"], p["move_s"], p["hold_s"], ctx)


def _summarize(p: dict, plan: dict, ctx: BuildContext) -> dict:
    return {"azimuth_deg": p["azimuth_deg"], "elevation_deg": p["elevation_deg"], **ik_summary(plan, ctx)}


POINT_RIGHT = Tool(
    name="point_right",
    description=("Point with the robot's right arm in a direction relative to the robot's body, hold, then lower the arm. "
                 "Use it when the user asks you to point in a direction or show a direction (e.g. 'point to your right'). "
                 "To point at a specific object you can see in the camera image, use point_at instead. "
                 "Reachable: from directly to the robot's right (azimuth -90) to slightly left of straight ahead (+20), "
                 "from slightly below horizontal (elevation -20) to 45 degrees up. "
                 "If the result is an error, the direction cannot be reached safely; say so briefly."),
    params=(
        Param("azimuth_deg", "Horizontal direction: 0 = straight ahead, negative = to the robot's right "
              "(-90 = directly right), positive = to the robot's left.", config.POINT_AZIMUTH_RANGE[0],
              config.POINT_AZIMUTH_RANGE[1], unit="°", hint="方位角：0 = 正前方，负 = 向右（−90 = 正右边），正 = 向左"),
        Param("elevation_deg", "Vertical direction: 0 = horizontal, positive = up, negative = down.",
              config.POINT_ELEVATION_RANGE[0], config.POINT_ELEVATION_RANGE[1], unit="°",
              hint="仰角：0 = 水平，正 = 向上，负 = 向下"),
        Param("move_s", "Time to raise the arm to the pointing pose.", 0.5, 10.0, unit="s",
              default=config.POINT_DEFAULT_MOVE_S, out_of_range="reject", step=0.1,
              hint="抬手用的时间；太快会按手臂限速自动延长"),
        Param("hold_s", "Time to hold the pointing pose before lowering the arm.", 0.0, 10.0, unit="s",
              default=config.POINT_DEFAULT_HOLD_S, out_of_range="reject", step=0.5,
              hint="指着停多久，之后 1 s 内交还运控、手臂放下"),
    ),
    build=_build,
    summarize=_summarize,
    # 不给 LLM：让模型自己把画面位置换算成身体角度指不准，指画面里的东西一律走 point_at。
    # 只留在审核页面上手动用（调试 IK / 自碰撞检查、核对手臂方向）
    expose_to_llm=False,
)
