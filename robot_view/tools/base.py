"""
Tool 的定义：一个 Tool = 名字 + 给 LLM 的描述 + 参数表 + build(参数) → 动作段列表。

参数表同时用于三处，保证 LLM、网页、后端看到的范围是同一份：
    declaration()   给 LLM 的函数声明（JSON Schema 子集：type / description / minimum / maximum / required，
                    Gemini 的 FunctionDeclaration、OpenAI tools 都能直接用）
    ui()            给 /review 页面自动生成表单（多了 unit / default / step / hint / 超范围怎么处理）
    validate()      后端校验：不是数字、缺必填、多了未知参数 → ValueError；超范围按 out_of_range 处理：
                      "clamp"  截到范围内，写一条 warning（角度类：LLM 说 "往左看 120°" 时转到最大角度就好）
                      "reject" 直接拒绝（时长类：给错了说明调用有问题，不猜）
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Optional

from ..motion.planner import Segment


@dataclass(frozen=True)
class Param:
    name: str
    description: str                      # 给 LLM 看（英文），也显示在页面上
    minimum: float
    maximum: float
    unit: str = ""                        # 页面显示用："°"、"s"
    default: Optional[float] = None       # None = 必填
    out_of_range: str = "clamp"           # "clamp" | "reject"
    step: float = 1.0                     # 页面输入框的步长
    hint: str = ""                        # 页面上的中文说明（方向等）

    @property
    def required(self) -> bool:
        return self.default is None


@dataclass(frozen=True)
class Tool:
    name: str
    description: str                                                     # 给 LLM 看（英文）
    params: tuple[Param, ...]
    build: Callable[[dict[str, float]], list[Segment]]                   # 校验后的参数 → 动作段
    summarize: Optional[Callable[[dict[str, float], dict], dict]] = field(default=None)
    # summarize(校验后的参数, plan_motion 的结果) → 计划里的 "effective"（实际生效的参数，含被延长后的时长）；
    # 不给时 effective = 校验后的参数

    def declaration(self) -> dict:
        props = {}
        for p in self.params:
            desc = p.description + (f" Unit: {p.unit}." if p.unit else "")
            if not p.required:
                desc += f" Default {p.default:g}."
            props[p.name] = {"type": "number", "description": desc, "minimum": p.minimum, "maximum": p.maximum}
        return {"name": self.name, "description": self.description,
                "parameters": {"type": "object", "properties": props,
                               "required": [p.name for p in self.params if p.required]}}

    def ui(self) -> dict:
        return {"name": self.name, "description": self.description,
                "params": [{"name": p.name, "description": p.description, "hint": p.hint, "unit": p.unit,
                            "minimum": p.minimum, "maximum": p.maximum, "default": p.default,
                            "required": p.required, "out_of_range": p.out_of_range, "step": p.step}
                           for p in self.params]}

    def validate(self, raw: dict) -> tuple[dict[str, float], list[str]]:
        """原始参数（可能是字符串、可能缺省）→（校验后的参数，warnings）。"""
        if not isinstance(raw, dict):
            raise ValueError(f"{self.name} 的参数应该是一个对象，收到 {raw!r}")
        known = {p.name for p in self.params}
        unknown = sorted(set(raw) - known)
        if unknown:
            raise ValueError(f"{self.name} 没有参数 {', '.join(unknown)}（可用：{', '.join(known)}）")
        out: dict[str, float] = {}
        warnings: list[str] = []
        for p in self.params:
            value = raw.get(p.name)
            if value is None or value == "":
                if p.required:
                    raise ValueError(f"{self.name} 缺少必填参数 {p.name}")
                value = p.default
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
