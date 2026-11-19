"""
通用轨迹规划：当前姿态 + 动作段列表 → 一个动作要发的全部报文帧。只做计算，不发送，也不关心是哪个动作、发给谁。

一个动作段 = "这几个关节在 move_s 秒内线性转到这些角度，然后保持 hold_s 秒"；段里没提到的关节保持上一段结束时的目标
（第一段之前 = 实测姿态，所以没提到的关节原地不动）。比如：

    look(yaw=30, pitch=10)   → [Segment({"head_yaw": 30°, "head_pitch": 10°}, move_s=1.5, hold_s=2)]
    左臂 当前 → A → B        → [Segment({左臂 5 个关节: A}, 2, 0), Segment({左臂 5 个关节: B}, 2, 1)]

按官方 arm_sdk 流程（enable / movej / release）生成帧，100 Hz：

    阶段      帧数                     权重 w      13 个关节的目标角
    ───────   ──────────────────      ────────   ─────────────────────────────────────────
    enable    1                       0 → 1      = 实测姿态（官方 enable()：先把目标设成实测再给权重，所以不会跳）
    move      每段 move_s × 100        1          上一段终点 → 本段终点，线性插值（官方 movej()）
    hold      每段 hold_s × 100        1          = 本段终点
    release   RELEASE_S × 100         1 → 0      = 最后一段终点；权重线性下降，最后一帧正好 0（官方 release()），
                                                 控制权交还运控，关节被运控收回到它自己的姿态

规划时的安全处理（都写进 warnings，审核时能看到）：
    - 目标角超出关节软限位（joints.py）→ 截到限位
    - 一段里任何关节的平均角速度超过它的限速（joints.py）→ 自动延长这段的 move_s
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import config
from .arm_sdk import make_frame
from .joints import ARM_SDK_SLOTS, BY_NAME, BY_SLOT


@dataclass
class Segment:
    targets: dict[str, float]          # 关节名 → 目标角（弧度）；没提到的关节保持上一段的目标
    move_s: float                      # 转过去用的时间（秒），> 0；太快会被自动延长
    hold_s: float = 0.0                # 到位后保持的时间（秒），≥ 0
    label: str = field(default="")     # 这一段的说明，写进计划方便阅读（如 "举到 A"）


def _check_segment(i: int, seg: Segment) -> None:
    if not seg.targets:
        raise ValueError(f"第 {i + 1} 段没有任何关节目标")
    for name, v in seg.targets.items():
        if name not in BY_NAME:
            raise ValueError(f"第 {i + 1} 段：没有叫 {name!r} 的 arm_sdk 关节（可用：{', '.join(BY_NAME)}）")
        if not math.isfinite(v):
            raise ValueError(f"第 {i + 1} 段：{name} 的目标角不是有限数值（{v!r}）")
    if not (math.isfinite(seg.move_s) and seg.move_s > 0):
        raise ValueError(f"第 {i + 1} 段：move_s 必须 > 0（收到 {seg.move_s!r}）")
    if not (math.isfinite(seg.hold_s) and seg.hold_s >= 0):
        raise ValueError(f"第 {i + 1} 段：hold_s 必须 ≥ 0（收到 {seg.hold_s!r}）")


def plan_motion(start_q: dict[int, float], segments: list[Segment], release_s: float = config.RELEASE_S) -> dict:
    """
    start_q  : 13 个 arm_sdk 槽位此刻的实测角度（弧度）
    segments : 动作段，按顺序执行
    返回 {frames, segments（实际生效的每段：目标、时长、帧范围）, warnings, start_q, target_q, n_frames, duration_s, frame_hz}；
    段不合法抛 ValueError。
    """
    if not segments:
        raise ValueError("至少要有一个动作段")
    for i, seg in enumerate(segments):
        _check_segment(i, seg)
    hz = config.FRAME_HZ
    warnings: list[str] = []
    start = {s: float(start_q[s]) for s in ARM_SDK_SLOTS}
    frames = [make_frame(0, 0.0, "enable", 1.0, start)]
    planned: list[dict] = []
    prev = dict(start)
    for i, seg in enumerate(segments):
        tag = f"第 {i + 1} 段" if len(segments) > 1 else ""
        # 1. 软限位
        target = dict(prev)
        for name, v in seg.targets.items():
            j = BY_NAME[name]
            lo, hi = math.radians(j.limit_deg[0]), math.radians(j.limit_deg[1])
            if not lo <= v <= hi:
                clipped = min(max(v, lo), hi)
                warnings.append(f"{tag}{name} {math.degrees(v):+.1f}° 超出软限位 {j.limit_deg[0]:+.1f}°～{j.limit_deg[1]:+.1f}°，"
                                f"已截到 {math.degrees(clipped):+.1f}°")
                v = clipped
            target[j.slot] = v
        # 2. 限速：哪个关节需要的时间最长，这段就至少用这么久
        move_s = seg.move_s
        need = {s: abs(math.degrees(target[s] - prev[s])) / BY_SLOT[s].max_speed_deg_s for s in ARM_SDK_SLOTS}
        slowest = max(need, key=need.get)
        if move_s < need[slowest]:
            j = BY_SLOT[slowest]
            warnings.append(f"{tag}{j.name} 转动 {abs(math.degrees(target[slowest] - prev[slowest])):.1f}° 用 {move_s:.2f} s "
                            f"超过速度上限 {j.max_speed_deg_s:.0f}°/s，move_s 已延长到 {need[slowest]:.2f} s")
            move_s = need[slowest]
        # 3. 逐帧：move 线性插值（最后一帧 e = 1 正好到达），然后 hold
        n_move = max(1, round(move_s * hz))
        n_hold = round(seg.hold_s * hz)
        first = len(frames)
        for k in range(1, n_move + 1):
            e = k / n_move
            q = {s: prev[s] + (target[s] - prev[s]) * e for s in ARM_SDK_SLOTS}
            frames.append(make_frame(len(frames), len(frames) / hz, "move", 1.0, q))
        for _ in range(n_hold):
            frames.append(make_frame(len(frames), len(frames) / hz, "hold", 1.0, target))
        planned.append({
            "label": seg.label,
            "targets_deg": {name: round(math.degrees(target[BY_NAME[name].slot]), 4) for name in seg.targets},
            "move_s": round(n_move / hz, 4), "hold_s": round(n_hold / hz, 4),
            "frames": [first, len(frames) - 1],
        })
        prev = target
    # 4. release：w = 1 − k/n，最后一帧 0；关节目标停在最后一段终点
    n_rel = max(1, round(release_s * hz))
    for k in range(1, n_rel + 1):
        frames.append(make_frame(len(frames), len(frames) / hz, "release", 1.0 - k / n_rel, prev))
    return {
        "segments": planned,
        "release_s": round(n_rel / hz, 4),
        "warnings": warnings,
        "frame_hz": hz,
        "start_q": {str(s): round(start[s], 6) for s in ARM_SDK_SLOTS},
        "target_q": {str(s): round(prev[s], 6) for s in ARM_SDK_SLOTS},
        "n_frames": len(frames),
        "duration_s": round(len(frames) / hz, 4),
        "frames": frames,
    }
