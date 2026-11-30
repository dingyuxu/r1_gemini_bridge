"""
Tool 层：给 LLM（voice_chat 通过 HTTP 调用）和 /review 页面用的动作。一个 tool = 名字 + 描述 + 参数表 + 参数 → 动作段。

    base.py     Tool / Param 定义：参数校验、给 LLM 的函数声明、给页面的表单描述
    look.py     look（转头看）
    point.py    point_right（右手指向某个方向：IK 求解 + 逐个候选做自碰撞检查）
    point_at.py point_at（右手指向画面里的物体：画面位置 + 距离 → 方向（motion/camera.py）→ 和 point_right 同一套 IK）
    jog.py      jog_joint（调试：单关节小幅转动，核对真机方向；不给 LLM）
    config.py   各 tool 的默认值

调用链：
    plan_tool("look", {"yaw_deg": 30, "pitch_deg": 10}, 当前 35 个关节角, 关节名, 自碰撞检查器)
      │ Tool.validate      参数 → 校验后的参数（超范围截断 / 拒绝）
      │ Tool.build         → 动作段列表（"头在 1.5 s 内转到 yaw 30° pitch 10°，保持 2 s"）
      │ motion.plan_motion → 每 10 ms 一帧的 LowCmd_（通用，和是哪个 tool 无关）
      │ checker.check      逐帧自碰撞检查（含 release 和中途中止的释放路径）；不通过 → ValueError，计划不存盘
      ▼
    计划（dict，可直接存成 JSON）→ execution/manager.py 存盘、审核、发送

加一个新动作：在这个目录写一个文件，定义一个 Tool（参数表 + build），然后加进下面的 TOOLS。
网页表单和给 LLM 的声明都从参数表自动生成，不用改别处；调试用的设 expose_to_llm=False。
"""
from __future__ import annotations

from typing import Optional

from ..motion.joints import ARM_SDK_SLOTS, BY_SLOT
from ..motion.planner import plan_motion
from .base import BuildContext, Param, Tool
from .jog import JOG
from .look import LOOK
from .point import POINT_RIGHT
from .point_at import POINT_AT

TOOLS: dict[str, Tool] = {t.name: t for t in (LOOK, POINT_RIGHT, POINT_AT, JOG)}

__all__ = ["TOOLS", "Param", "Tool", "get_tool", "plan_tool", "tool_declarations", "tool_ui"]


def get_tool(name: str) -> Tool:
    if name not in TOOLS:
        raise KeyError(f"没有叫 {name!r} 的动作（可用：{', '.join(TOOLS)}）")
    return TOOLS[name]


def tool_declarations() -> list[dict]:
    """给 LLM 的函数声明：只有 expose_to_llm 的 tool（调试 tool 不在里面）。"""
    return [t.declaration() for t in TOOLS.values() if t.expose_to_llm]


def tool_ui() -> list[dict]:
    """全部 tool 给 /review 页面的表单描述（给 LLM 的排前面，调试的标 debug）。"""
    return [t.ui() for t in sorted(TOOLS.values(), key=lambda t: not t.expose_to_llm)]


def plan_tool(name: str, params: dict, q_start, names: dict[int, str], checker=None) -> dict:
    """
    name    : tool 名
    params  : 原始参数（来自 LLM 或页面，可能是字符串）
    q_start : 此刻实测的 35 个槽位关节角（弧度）；规划用其中 13 个 arm_sdk 关节，自碰撞检查用全部（腿决定大腿在哪）
    names   : 槽位 → 关节名，写进计划方便阅读
    checker : motion.collision.SelfCollisionChecker；None = 不做自碰撞检查（只有离线检查脚本这样用）
    返回计划（dict）；没有这个 tool 抛 KeyError，参数不合法或自碰撞检查没通过抛 ValueError。
    """
    tool = get_tool(name)
    checked, warnings = tool.validate(params)
    start_q = {s: float(q_start[s]) for s in ARM_SDK_SLOTS}
    ctx = BuildContext(start={BY_SLOT[s].name: v for s, v in start_q.items()}, q35=q_start, checker=checker)
    motion = plan_motion(start_q, tool.build(checked, ctx))
    collision = None
    if checker is not None:
        collision = checker.check(motion["frames"], q_start)
        if not collision["ok"]:
            raise ValueError(collision["violation"] + "（计划没有存盘，换个角度或方向再试）")
    effective = tool.summarize(checked, motion, ctx) if tool.summarize else checked
    return {
        "action": tool.name,
        "request": dict(params),
        "effective": effective,
        **{k: motion[k] for k in ("segments", "release_s")},
        "warnings": warnings + ctx.warnings + motion["warnings"],
        "collision": collision,
        "frame_hz": motion["frame_hz"],
        "joints": {str(s): names.get(s, str(s)) for s in ARM_SDK_SLOTS},
        **{k: motion[k] for k in ("start_q", "target_q", "n_frames", "duration_s", "frames")},
    }
