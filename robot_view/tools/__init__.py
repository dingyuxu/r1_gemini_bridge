"""
Tool 层：给 LLM（以后 voice_chat 通过 HTTP 调用）和 /review 页面用的动作。一个 tool = 名字 + 描述 + 参数表 + 参数 → 动作段。

    base.py     Tool / Param 定义：参数校验、给 LLM 的函数声明、给页面的表单描述
    look.py     look（转头看）
    config.py   各 tool 的默认值

调用链：
    plan_tool("look", {"yaw_deg": 30, "pitch_deg": 10}, 当前姿态, 关节名)
      │ Tool.validate      参数 → 校验后的参数（超范围截断 / 拒绝）
      │ Tool.build         → 动作段列表（"头在 1.5 s 内转到 yaw 30° pitch 10°，保持 2 s"）
      │ motion.plan_motion → 每 10 ms 一帧的 LowCmd_（通用，和是哪个 tool 无关）
      ▼
    计划（dict，可直接存成 JSON）→ execution/manager.py 存盘、审核、发送

加一个新动作：在这个目录写一个文件，定义一个 Tool（参数表 + build），然后加进下面的 TOOLS。
网页表单和给 LLM 的声明都从参数表自动生成，不用改别处。
"""
from __future__ import annotations

from ..motion.joints import ARM_SDK_SLOTS
from ..motion.planner import plan_motion
from .base import Param, Tool
from .look import LOOK

TOOLS: dict[str, Tool] = {t.name: t for t in (LOOK,)}

__all__ = ["TOOLS", "Param", "Tool", "get_tool", "plan_tool", "tool_declarations", "tool_ui"]


def get_tool(name: str) -> Tool:
    if name not in TOOLS:
        raise KeyError(f"没有叫 {name!r} 的动作（可用：{', '.join(TOOLS)}）")
    return TOOLS[name]


def tool_declarations() -> list[dict]:
    """全部 tool 给 LLM 的函数声明。"""
    return [t.declaration() for t in TOOLS.values()]


def tool_ui() -> list[dict]:
    """全部 tool 给 /review 页面的表单描述。"""
    return [t.ui() for t in TOOLS.values()]


def plan_tool(name: str, params: dict, start_q: dict[int, float], names: dict[int, str]) -> dict:
    """
    name    : tool 名
    params  : 原始参数（来自 LLM 或页面，可能是字符串）
    start_q : 13 个 arm_sdk 槽位此刻的实测角度（弧度）
    names   : 槽位 → 关节名，写进计划方便阅读
    返回计划（dict）；没有这个 tool 抛 KeyError，参数不合法抛 ValueError。
    """
    tool = get_tool(name)
    checked, warnings = tool.validate(params)
    motion = plan_motion(start_q, tool.build(checked))
    effective = tool.summarize(checked, motion) if tool.summarize else checked
    return {
        "action": tool.name,
        "request": dict(params),
        "effective": effective,
        **{k: motion[k] for k in ("segments", "release_s")},
        "warnings": warnings + motion["warnings"],
        "frame_hz": motion["frame_hz"],
        "joints": {str(s): names.get(s, str(s)) for s in ARM_SDK_SLOTS},
        **{k: motion[k] for k in ("start_q", "target_q", "n_frames", "duration_s", "frames")},
    }
