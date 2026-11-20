"""
jog_joint（调试）：一个关节相对当前实测角度小幅转动，停一下，再交还运控。用来在真机上逐个核对关节方向，不给 LLM 用。

    参数        范围                 说明
    joint       13 个 arm_sdk 关节    页面上会显示这个关节"角度为正"在模型里是什么动作（motion/joints.py 的 DIRECTION）
    delta_deg   ±15°（超出拒绝）       相对当前实测角度；超出关节软限位会被截断并写 warning
    move_s      0.5–5 s，默认 1.5      10° 用 1.5 s ≈ 7°/s，很慢
    hold_s      0–5 s，默认 1          到位后停一下，方便对照；之后 1 s release，运控把关节收回原位

和所有动作一样会做自碰撞检查（motion/collision.py）：比如站姿下右肩 roll +10°（往里收）手会碰到大腿，计划直接被拒绝，
这时用 −10° 一样能核对方向。

核对方法（真机，DEVICE=r1）：同时看着真机和 3D 孪生视图（http://127.0.0.1:8010/，画的是真机实测角度）。
    孪生视图里关节的转动方向和真机一致 → 模型的方向约定和真机一致，可以记进 joints.py 的 VERIFIED_ON_ROBOT；
    方向相反 → 停下来，模型和真机的约定对不上，先别做这个关节的动作。
"""
from __future__ import annotations

import math

from ..motion.joints import BY_NAME, DIRECTION, JOINTS, VERIFIED_ON_ROBOT
from ..motion.planner import Segment
from . import config
from .base import BuildContext, Param, Tool


def _build(p: dict, ctx: BuildContext) -> list[Segment]:
    name = p["joint"]
    return [Segment(targets={name: ctx.start[name] + math.radians(p["delta_deg"])}, move_s=p["move_s"], hold_s=p["hold_s"],
                    label=f"{name} {p['delta_deg']:+g}°")]


def _summarize(p: dict, plan: dict, ctx: BuildContext) -> dict:
    name = p["joint"]
    seg = plan["segments"][0]
    frm = math.degrees(plan["start_q"][str(BY_NAME[name].slot)])
    to = seg["targets_deg"][name]
    return {"joint": name, "delta_deg": round(to - frm, 2), "from_deg": round(frm, 2), "to_deg": round(to, 2),
            "move_s": seg["move_s"], "hold_s": seg["hold_s"], "release_s": plan["release_s"]}


def _hint(name: str) -> str:
    checked = VERIFIED_ON_ROBOT.get(name)
    return f"模型里：{DIRECTION[name]}" + (f"（真机 {checked} 已核对）" if checked else "（真机还没核对）")


JOG = Tool(
    name="jog_joint",
    description="调试：一个关节相对当前角度小幅转动，停一下再交还运控。用来在真机上核对关节方向，不给 LLM 用。",
    params=(
        Param("joint", "要转的关节", default=config.JOG_DEFAULT_JOINT,
              choices=tuple(j.name for j in JOINTS), choice_hints=tuple(_hint(j.name) for j in JOINTS),
              hint="对照真机和 3D 孪生视图，看转动方向是否一致"),
        Param("delta_deg", "相对当前实测角度转多少", -config.JOG_MAX_DELTA_DEG, config.JOG_MAX_DELTA_DEG, unit="°",
              default=config.JOG_DEFAULT_DELTA_DEG, out_of_range="reject",
              hint="正负都试一下；某个方向会碰到身体时计划会被拒绝，换另一个方向即可"),
        Param("move_s", "转过去用的时间", 0.5, 5.0, unit="s", default=config.JOG_DEFAULT_MOVE_S, out_of_range="reject",
              step=0.1, hint="越慢越安全"),
        Param("hold_s", "到位后停多久", 0.0, 5.0, unit="s", default=config.JOG_DEFAULT_HOLD_S, out_of_range="reject",
              step=0.5, hint="停一下方便对照，之后 1 s 内交还运控、关节回原位"),
    ),
    build=_build,
    summarize=_summarize,
    expose_to_llm=False,
)
