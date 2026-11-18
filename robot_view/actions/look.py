"""
look（转头看）的规划：给定"往哪看"，一次性算出整个动作要发的全部报文帧。只做计算，不发送，也不关心发给仿真还是真机。

参考项目 ArmTool 的 look：yaw_deg 正 = 向左、负 = 向右，pitch_deg 正 = 低头、负 = 抬头，
到达方式是官方 movej()——从当前角度线性插值到目标角度。这里按官方 arm_sdk 流程把一次 look 拆成四段：

    阶段      帧数（100 Hz）           权重 w      头的目标角                 其余 11 个上半身关节
    ───────   ──────────────────      ────────   ───────────────────────   ─────────────────────
    enable    1                       0 → 1      = 当前角度（所以不会跳）      = 当前角度，原地不动
    move      move_s × 100            1          当前 → 目标，线性插值        = 当前角度
    hold      hold_s × 100            1          = 目标                     = 当前角度
    release   RELEASE_S × 100         1 → 0      = 目标                     = 当前角度
                                      线性下降，最后一帧正好 0：控制权交还运控，头被运控收回到站姿（正前方）

规划时的安全处理（都会写进计划的 warnings，审核时能看到）：
    - 目标角超出软限位（config.HEAD_PITCH_LIMIT_DEG / HEAD_YAW_LIMIT_DEG）→ 截到限位
    - 转得太快（平均角速度 > HEAD_MAX_SPEED_DEG_S）→ 自动延长 move_s
起始姿势由调用方给（ActionManager 从 get_joint_angles 读）；发送前还会再核对一次（manager.py）。
"""
from __future__ import annotations

import math

from . import config
from .arm_sdk import ARM_SDK_SLOTS, HEAD_PITCH, HEAD_YAW, make_frame


def _number(value, name: str, lo: float, hi: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 应该是数字，收到 {value!r}") from None
    if not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError(f"{name} 应在 {lo}–{hi} 之间，收到 {value!r}")
    return v


def plan_look(start_q: dict[int, float], names: dict[int, str], yaw_deg, pitch_deg,
              move_s=config.LOOK_DEFAULT_MOVE_S, hold_s=config.LOOK_DEFAULT_HOLD_S) -> dict:
    """
    start_q : 13 个 arm_sdk 槽位此刻的实测角度（弧度）
    names   : 槽位 → 关节名，写进计划方便阅读
    返回计划（dict，可直接存成 JSON）；参数不合法抛 ValueError。
    """
    request = {"yaw_deg": yaw_deg, "pitch_deg": pitch_deg, "move_s": move_s, "hold_s": hold_s}
    yaw = _number(yaw_deg, "yaw_deg", -180, 180)
    pitch = _number(pitch_deg, "pitch_deg", -90, 90)
    move_s = _number(move_s, "move_s", 0.2, 10)
    hold_s = _number(hold_s, "hold_s", 0, 30)
    warnings: list[str] = []

    # 1. 软限位
    lim_p, lim_y = config.HEAD_PITCH_LIMIT_DEG, config.HEAD_YAW_LIMIT_DEG
    if abs(pitch) > lim_p:
        warnings.append(f"pitch {pitch:+.1f}° 超出软限位 ±{lim_p}°，已截到 {math.copysign(lim_p, pitch):+.1f}°")
        pitch = math.copysign(lim_p, pitch)
    if abs(yaw) > lim_y:
        warnings.append(f"yaw {yaw:+.1f}° 超出软限位 ±{lim_y}°，已截到 {math.copysign(lim_y, yaw):+.1f}°")
        yaw = math.copysign(lim_y, yaw)

    start = {s: float(start_q[s]) for s in ARM_SDK_SLOTS}
    target = dict(start)
    target[HEAD_PITCH] = math.radians(pitch)
    target[HEAD_YAW] = math.radians(yaw)

    # 2. 速度上限：转动幅度最大的那个关节，平均角速度不能超过 HEAD_MAX_SPEED_DEG_S
    span_deg = max(abs(math.degrees(target[s] - start[s])) for s in (HEAD_PITCH, HEAD_YAW))
    min_move = span_deg / config.HEAD_MAX_SPEED_DEG_S
    if move_s < min_move:
        warnings.append(f"转动 {span_deg:.1f}° 用 {move_s:.2f} s 超过速度上限 {config.HEAD_MAX_SPEED_DEG_S:.0f}°/s，"
                        f"move_s 已延长到 {min_move:.2f} s")
        move_s = min_move

    # 3. 逐帧生成
    hz = config.FRAME_HZ
    n_move = max(1, round(move_s * hz))
    n_hold = round(hold_s * hz)
    n_rel = max(1, round(config.RELEASE_S * hz))
    frames = [make_frame(0, 0.0, "enable", 1.0, start)]
    for i in range(1, n_move + 1):                                   # move：线性插值，最后一帧 e = 1
        e = i / n_move
        q = {s: start[s] + (target[s] - start[s]) * e for s in ARM_SDK_SLOTS}
        frames.append(make_frame(len(frames), len(frames) / hz, "move", 1.0, q))
    for _ in range(n_hold):                                          # hold
        frames.append(make_frame(len(frames), len(frames) / hz, "hold", 1.0, target))
    for k in range(1, n_rel + 1):                                    # release：w = 1 − k/n，最后一帧 0
        frames.append(make_frame(len(frames), len(frames) / hz, "release", 1.0 - k / n_rel, target))

    return {
        "action": "look",
        "request": request,
        "effective": {"yaw_deg": yaw, "pitch_deg": pitch, "move_s": round(n_move / hz, 4),
                      "hold_s": round(n_hold / hz, 4), "release_s": round(n_rel / hz, 4)},
        "warnings": warnings,
        "frame_hz": hz,
        "joints": {str(s): names.get(s, str(s)) for s in ARM_SDK_SLOTS},
        "start_q": {str(s): round(start[s], 6) for s in ARM_SDK_SLOTS},
        "target_q": {str(s): round(target[s], 6) for s in ARM_SDK_SLOTS},
        "n_frames": len(frames),
        "duration_s": round(len(frames) / hz, 4),
        "frames": frames,
    }
