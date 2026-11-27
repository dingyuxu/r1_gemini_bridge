"""
point_at（右手指向画面里的物体）：模型给出物体在相机画面里的位置和大概多远，右臂伸出去指向它，停一会儿，再放下。

    参数          范围                  超范围
    x             0–1000                拒绝；物体中心在最新一帧画面里的横向位置，0 = 最左，1000 = 最右
    y             0–1000                拒绝；纵向位置，0 = 最上，1000 = 最下
    distance_m    0.2–20 m              截到范围内 + warning；物体离相机多远（模型估计的）
    move_s        0.5–10 s，默认 5       拒绝；同 point_right
    hold_s        0–10 s，默认 2         拒绝；同 point_right

怎么算：
    ① motion/camera.py：画面上的点 + 距离 + 此刻实测的头部关节角 → 物体在上身坐标系里的位置 → 从右肩指过去的方位角 / 仰角
    ② 方向不在右手范围内（tools/config.py 的 POINT_AZIMUTH_RANGE / POINT_ELEVATION_RANGE）→ 拒绝并说明在哪边。
       不截断：截到范围边上等于指着别的地方，不如直接说指不到
    ③ 物体离右肩不到 POINT_AT_MIN_REACH_M → 拒绝：手臂伸直时肩到手尖约 0.47 m，再近手会碰到它
    ④ tools/point.py 的 solve_direction：IK + 逐个候选做自碰撞检查（和 point_right 同一套）

指得准不准取决于四件事（按影响从大到小）：
    相机参数   motion/camera.py 的视场角、镜头类型、安装位置。两台相机都还没标定，计划里会带一条警告
    画面位置   模型给的 (x, y) 准不准。voice_chat 每次调用会把这个点标在当时的画面上存下来（POINT_DUMP_DIR），可以直接看
    距离       模型估的。差 50% 时：物体在 1 m 处指偏约 4°，2 m 处约 2°，越远影响越小
    手臂到位   仿真里手臂停稳后比指令低 5°～7°（重力下垂，报文里前馈力矩是 0）；真机上差多少要看发送记录的跟踪误差
还有一处没处理：用的是"调用这一刻"的头部角度。如果画面是头转动过程中拍的（look 还没做完），方向会偏；头停稳后再指就没有这个问题。

只有右手：物体在左前方（方位角 > +20°）时指不到。左臂的关节方向还没在真机上核对过（motion/joints.py），所以先不做左手。
"""
from __future__ import annotations

from ..motion import camera
from ..motion.planner import Segment
from . import config
from .base import BuildContext, Param, Tool
from .point import ik_summary, solve_direction

_GEO: dict[int, camera.CameraGeometry] = {}      # 每个模型一份（自己的 MjData），第一次用时创建


def _geometry(r1) -> camera.CameraGeometry:
    if id(r1) not in _GEO:
        _GEO[id(r1)] = camera.CameraGeometry(r1)
    return _GEO[id(r1)]


def _out_of_reach(az: float, el: float) -> str:
    """方向不在右手范围内时的原因；在范围内返回空字符串。"""
    (a0, a1), (e0, e1) = config.POINT_AZIMUTH_RANGE, config.POINT_ELEVATION_RANGE
    if az > a1:
        return f"它在左前方（方位角 {az:+.1f}°），右手最多指到 {a1:+g}°，再往左要横过身体"
    if az < a0:
        return f"它在右后方（方位角 {az:+.1f}°），右手最多指到 {a0:+g}°"
    if el > e1:
        return f"它太高了（仰角 {el:+.1f}°），右手最多指到 {e1:+g}°"
    if el < e0:
        return f"它太低、太靠近脚下了（仰角 {el:+.1f}°），右手最多指到 {e0:+g}°"
    return ""


def _build(p: dict, ctx: BuildContext) -> list[Segment]:
    if ctx.checker is None:
        raise ValueError("point_at 需要自碰撞检查器（IK 解要先过自碰撞检查才能用）")
    cam = camera.active_camera()
    loc = _geometry(ctx.checker.r1).locate(cam, ctx.q35, p["x"], p["y"], p["distance_m"])
    az, el = round(loc.azimuth_deg, 1), round(loc.elevation_deg, 1)
    where = f"画面 ({p['x']:.0f}, {p['y']:.0f})、距离 {p['distance_m']:.2f} m"
    why = _out_of_reach(az, el)
    if why:
        raise ValueError(f"右手指不到这个物体（{where}）：{why}")
    if loc.reach_m < config.POINT_AT_MIN_REACH_M:
        raise ValueError(f"这个物体太近了（{where}）：离右肩只有 {loc.reach_m:.2f} m，手臂伸直会碰到它"
                         f"（至少要 {config.POINT_AT_MIN_REACH_M:g} m）")
    ctx.notes.update(azimuth_deg=az, elevation_deg=el, reach_m=round(loc.reach_m, 2), camera=cam.name,
                     target_xyz_m=[round(float(v), 3) for v in loc.point])
    if not cam.verified:
        ctx.warnings.append(f"相机参数还没标定（{cam.name}：{cam.lens}，水平视场角 {cam.hfov_deg:g}°，都是估计值），"
                            "指的方向可能偏，越靠画面边缘偏得越多")
    return solve_direction(az, el, p["move_s"], p["hold_s"], ctx,
                           label=f"右手指向{where}的物体：方位角 {az:+g}°、仰角 {el:+g}°")


def _summarize(p: dict, plan: dict, ctx: BuildContext) -> dict:
    n = ctx.notes
    return {"x": p["x"], "y": p["y"], "distance_m": p["distance_m"],
            "azimuth_deg": n.get("azimuth_deg"), "elevation_deg": n.get("elevation_deg"),
            "target_xyz_m": n.get("target_xyz_m"), "reach_m": n.get("reach_m"), "camera": n.get("camera"),
            **ik_summary(plan, ctx)}


POINT_AT = Tool(
    name="point_at",
    description=("Point with the robot's right arm at an object you can see in the camera image, hold, then lower the arm. "
                 "Use this (not point_right) whenever the user asks you to point at a thing you can see. "
                 "Give the position of the object's center in the most recent camera frame and your best estimate "
                 "of how far the object is from the camera. "
                 "The right arm reaches from directly right to slightly left of straight ahead, so objects in the far "
                 "left of the image, very close objects, and objects right at the robot's feet cannot be pointed at. "
                 "If the result is an error, say briefly why you cannot point at it."),
    params=(
        Param("x", "Horizontal position of the object's center in the latest camera frame, normalized to 0-1000: "
              "0 = left edge, 500 = center, 1000 = right edge.", 0.0, 1000.0, out_of_range="reject",
              hint="物体中心在画面里的横向位置：0 = 最左，500 = 中间，1000 = 最右"),
        Param("y", "Vertical position of the object's center in the latest camera frame, normalized to 0-1000: "
              "0 = top edge, 500 = center, 1000 = bottom edge.", 0.0, 1000.0, out_of_range="reject",
              hint="物体中心在画面里的纵向位置：0 = 最上，500 = 中间，1000 = 最下"),
        Param("distance_m", "Your best estimate of the straight-line distance from the camera to the object. "
              "It matters most for objects closer than 2 m.", config.POINT_AT_DISTANCE_RANGE[0],
              config.POINT_AT_DISTANCE_RANGE[1], unit="m", step=0.1,
              hint="物体离相机多远（估计）；2 m 以内影响大：相机在头上、手臂从肩膀伸出去，越近两边看过去的方向差得越多"),
        Param("move_s", "Time to raise the arm to the pointing pose.", 0.5, 10.0, unit="s",
              default=config.POINT_DEFAULT_MOVE_S, out_of_range="reject", step=0.1,
              hint="抬手用的时间；太快会按手臂限速自动延长"),
        Param("hold_s", "Time to hold the pointing pose before lowering the arm.", 0.0, 10.0, unit="s",
              default=config.POINT_DEFAULT_HOLD_S, out_of_range="reject", step=0.5,
              hint="指着停多久，之后 1 s 内交还运控、手臂放下"),
    ),
    build=_build,
    summarize=_summarize,
)
