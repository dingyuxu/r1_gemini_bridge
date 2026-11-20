"""
look（转头看）：yaw / pitch → 头部两个关节的一个动作段。帧怎么算交给通用的 motion/planner.py。

    参数        范围                         超范围
    yaw_deg     头偏航软限位（±86°）          截到范围内 + warning；正 = 向左转，负 = 向右转
    pitch_deg   头俯仰软限位（±31.5°）        截到范围内 + warning；正 = 低头，负 = 抬头
    move_s      0.2–10 s，默认 1.5            拒绝；转得太快时 planner 会自动延长（头限速 60°/s）
    hold_s      0–30 s，默认 2                拒绝；之后 1 s release，头由运控收回到正前方

方向约定和参考项目 ArmTool 的 look 一致，2026-11-18 在真机上验证过。
"""
from __future__ import annotations

import math

from ..motion.joints import BY_NAME
from ..motion.planner import Segment
from . import config
from .base import BuildContext, Param, Tool

_YAW = BY_NAME["head_yaw"].limit_deg
_PITCH = BY_NAME["head_pitch"].limit_deg


def _build(p: dict, ctx: BuildContext) -> list[Segment]:
    return [Segment(targets={"head_pitch": math.radians(p["pitch_deg"]), "head_yaw": math.radians(p["yaw_deg"])},
                    move_s=p["move_s"], hold_s=p["hold_s"], label="转头")]


def _summarize(p: dict, plan: dict, ctx: BuildContext) -> dict:
    seg = plan["segments"][0]
    return {"yaw_deg": p["yaw_deg"], "pitch_deg": p["pitch_deg"], "move_s": seg["move_s"], "hold_s": seg["hold_s"],
            "release_s": plan["release_s"]}


LOOK = Tool(
    name="look",
    description=("Turn the robot's head to look in a direction, hold for a while, then return to facing forward. "
                 "Angles are relative to straight ahead."),
    params=(
        Param("yaw_deg", "Head yaw angle. Positive turns left, negative turns right.", _YAW[0], _YAW[1],
              unit="°", hint="偏航：正 = 向左转，负 = 向右转"),
        Param("pitch_deg", "Head pitch angle. Positive looks down, negative looks up.", _PITCH[0], _PITCH[1],
              unit="°", hint="俯仰：正 = 低头，负 = 抬头"),
        Param("move_s", "Time to turn to the target.", 0.2, 10.0, unit="s", default=config.LOOK_DEFAULT_MOVE_S,
              out_of_range="reject", step=0.1, hint="转过去用的时间；太快会被自动延长（头限速 60°/s）"),
        Param("hold_s", "Time to hold the pose before returning to forward.", 0.0, 30.0, unit="s",
              default=config.LOOK_DEFAULT_HOLD_S, out_of_range="reject", step=0.5,
              hint="到位后保持多久，之后 1 s 内交还运控、头回正"),
    ),
    build=_build,
    summarize=_summarize,
)
