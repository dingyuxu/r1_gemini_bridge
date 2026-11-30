"""
Tool 的定义：一个 Tool = 名字 + 描述 + 参数表 + build(参数, 上下文) → 动作段列表。

参数表同时用于三处，保证 LLM、网页、后端看到的范围是同一份：
    declaration()   给 LLM 的函数声明（JSON Schema 子集：type / description / minimum / maximum / enum / required，
                    Gemini 的 FunctionDeclaration、OpenAI tools 都能直接用）
    ui()            给 /review 页面自动生成表单（多了 unit / default / step / hint / 超范围怎么处理 / 选项说明）
    validate()      后端校验：缺必填、多了未知参数、类型不对 → ValueError；
                    数字参数超范围按 out_of_range 处理：
                      "clamp"  截到范围内，写一条 warning（角度类：LLM 说 "往左看 120°" 时转到最大角度就好）
                      "reject" 直接拒绝（时长、调试幅度类：给错了说明调用有问题，不猜）
                    选项参数（choices）只能取其中之一，否则拒绝

expose_to_llm=False 的 tool（调试用，如 jog_joint）只出现在审核页面，不会出现在给 LLM 的声明里；
voice_chat 那边也只转发它从声明里拿到的名字（model_output/actions/robot_view_client.py），双重保险。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Union

from ..motion.planner import Segment

Value = Union[float, str]


@dataclass
class BuildContext:
    """plan_tool 交给 build / summarize 的上下文。"""
    start: dict[str, float]               # 13 个 arm_sdk 关节此刻的实测角度 {关节名: 弧度}
    q35: Any                              # 此刻实测的 35 个槽位关节角（IK、自碰撞检查要全部关节）
    checker: Any = None                   # motion.collision.SelfCollisionChecker；None = 离线脚本，不做自碰撞检查
    notes: dict = field(default_factory=dict)   # build 可以往这里写额外信息（如 IK 误差），summarize 再取出来
    warnings: list = field(default_factory=list)   # build 发现的问题（如相机没标定），plan_tool 并进计划的 warnings


@dataclass(frozen=True)
class Param:
    name: str
    description: str                      # 给 LLM 看（英文），也显示在页面上
    minimum: Optional[float] = None       # 数字参数的范围；选项参数不用
    maximum: Optional[float] = None
    unit: str = ""                        # 页面显示用："°"、"s"
    default: Optional[Value] = None       # None = 必填
    out_of_range: str = "clamp"           # 数字参数超范围："clamp" | "reject"
    step: float = 1.0                     # 页面输入框的步长
    hint: str = ""                        # 页面上的中文说明（方向等）
    choices: tuple[str, ...] = ()         # 非空 = 选项参数（字符串，只能取其中之一）
    choice_hints: tuple[str, ...] = ()    # 和 choices 一一对应的中文说明（页面上选中时显示）

    @property
    def required(self) -> bool:
        return self.default is None

    @property
    def kind(self) -> str:
        return "choice" if self.choices else "number"


@dataclass(frozen=True)
class Tool:
    name: str
    description: str                                                     # 给 LLM 看（英文）；调试 tool 可以写中文
    params: tuple[Param, ...]
    build: Callable[[dict[str, Value], BuildContext], list[Segment]]
    # build(校验后的参数, 上下文) → 动作段；做不到（如 IK 无解、每个解都会碰到身体）时抛 ValueError 说明原因
    summarize: Optional[Callable[[dict[str, Value], dict, BuildContext], dict]] = field(default=None)
    # summarize(校验后的参数, plan_motion 的结果, 上下文) → 计划里的 "effective"（实际生效的参数，含被延长后的时长）；
    # 不给时 effective = 校验后的参数
    expose_to_llm: bool = True                                           # False = 只在审核页面用（调试）

    def declaration(self) -> dict:
        props = {}
        for p in self.params:
            desc = p.description + (f" Unit: {p.unit}." if p.unit else "")
            if not p.required:
                desc += f" Default {p.default:g}." if isinstance(p.default, (int, float)) else f" Default {p.default}."
            if p.kind == "choice":
                props[p.name] = {"type": "string", "description": desc, "enum": list(p.choices)}
            else:
                props[p.name] = {"type": "number", "description": desc, "minimum": p.minimum, "maximum": p.maximum}
        return {"name": self.name, "description": self.description,
                "parameters": {"type": "object", "properties": props,
                               "required": [p.name for p in self.params if p.required]}}

    def ui(self) -> dict:
        return {"name": self.name, "description": self.description, "debug": not self.expose_to_llm,
                "params": [{"name": p.name, "kind": p.kind, "description": p.description, "hint": p.hint, "unit": p.unit,
                            "minimum": p.minimum, "maximum": p.maximum, "default": p.default,
                            "required": p.required, "out_of_range": p.out_of_range, "step": p.step,
                            "choices": list(p.choices), "choice_hints": list(p.choice_hints)}
                           for p in self.params]}

    def validate(self, raw: dict) -> tuple[dict[str, Value], list[str]]:
        """原始参数（可能是字符串、可能缺省）→（校验后的参数，warnings）。"""
        if not isinstance(raw, dict):
            raise ValueError(f"{self.name} 的参数应该是一个对象，收到 {raw!r}")
        known = {p.name for p in self.params}
        unknown = sorted(set(raw) - known)
        if unknown:
            raise ValueError(f"{self.name} 没有参数 {', '.join(unknown)}（可用：{', '.join(known)}）")
        out: dict[str, Value] = {}
        warnings: list[str] = []
        for p in self.params:
            value = raw.get(p.name)
            if value is None or value == "":
                if p.required:
                    raise ValueError(f"{self.name} 缺少必填参数 {p.name}")
                value = p.default
            if p.kind == "choice":
                if value not in p.choices:
                    raise ValueError(f"{p.name} 只能是 {', '.join(p.choices)} 之一，收到 {value!r}")
                out[p.name] = value
                continue
            try:
                v = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{p.name} 应该是数字，收到 {value!r}") from None
            if not math.isfinite(v):
                raise ValueError(f"{p.name} 应该是有限的数字，收到 {value!r}")
            if not p.minimum <= v <= p.maximum:
                rng = f"{p.minimum:g}～{p.maximum:g}{p.unit}"
                if p.out_of_range == "reject":
                    raise ValueError(f"{p.name} 应在 {rng} 之间，收到 {value!r}")
                clipped = min(max(v, p.minimum), p.maximum)
                warnings.append(f"{p.name} = {v:+g}{p.unit} 超出范围 {rng}，已截到 {clipped:+g}{p.unit}")
                v = clipped
            out[p.name] = v
        return out, warnings
