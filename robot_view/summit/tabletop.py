"""内置演示：独立的 R1 和桌面两个 MuJoCo 世界，以相同物理步长离线推进。

Revo2 仅有显示模型，没有手指碰撞体。本例的抓取是近端绑定，不模拟夹力或负载反馈：
掌心接近后按实测腕部位置携带物体，保持文具水平。松手后不再写姿态或速度，
由桌面世界中的重力、文具/本子/桌面的接触决定结果。不能用于任意相机画面或真机。
"""
from __future__ import annotations

import math

import mujoco
import numpy as np

from ..model import load_r1
from ..motion.collision import SelfCollisionChecker
from ..motion.joints import JOINTS
from ..motion.planner import Segment, plan_motion
from ..sim.simulator import Simulator


# 全长、中心，R1 世界坐标系（米），笔和本子长轴沿 X。桌面 z = 0.72。
_TABLE = {"pos": [0.49, -0.12, 0.70], "size": [0.42, 0.8, 0.04]}
_SIZE = {"pen": [0.145, 0.016, 0.016], "book": [0.21, 0.15, 0.020], "eraser": [0.055, 0.032, 0.024]}
_ARM = ("right_shoulder_pitch", "right_shoulder_roll", "right_shoulder_yaw", "right_elbow", "right_wrist_roll")
# Revo2 显示模型里腕部局部 +X 指向指尖、+Y 为掌侧；量取合拢手指下方的抓取点。
_TCP = np.array([0.168, 0.062, 0.0])
_XY = {"pen": (0.391, -0.229), "eraser": (0.374, -0.312), "book": (0.424, -0.054)}


def scene_layout() -> dict:
    """只读预览用初始布局，不编译模型；每次返回独立副本。"""
    surface = _TABLE["pos"][2] + _TABLE["size"][2] / 2
    return {
        "table": {key: list(value) for key, value in _TABLE.items()},
        "objects": [{"id": name, "size": list(size)} for name, size in _SIZE.items()],
        "poses": {name: [*_XY[name], surface + size[2] / 2, 1, 0, 0, 0] for name, size in _SIZE.items()},
    }


def _plan(sim: Simulator, item: str) -> dict:
    q = sim.joint_angles()
    rest = {j.name: float(q[j.slot]) for j in JOINTS if j.name in _ARM}
    # 仅针对上面的固定布局标定（度），含 PD 和重力下垂。先向后屈肘，手指高过桌沿后再前伸。
    fold = (55, -16, -14, -48, -75)
    pick = (-16, -14, -12, 10, -75) if item == "pen" else (-16, -21, -24, 15, -69)
    above = (*pick[:3], pick[3] - 18, pick[4])
    place = (-30, -8, 16, 12, -78)
    high = (*place[:3], place[3] - 15, place[4])

    def arm(angles):
        return dict(zip(_ARM, map(math.radians, angles)))

    def look(yaw, pitch):
        return {"head_yaw": math.radians(yaw), "head_pitch": math.radians(pitch)}

    segments = [
        Segment(look(-30 if item == "pen" else -40, 29), 0.8, 0.4, "locate"),
        Segment(arm(fold), 1.9, 0.15, "fold"),
        Segment(arm(above), 1.4, 0.15, "approach"),
        Segment(arm(pick), 0.7, 0.75, "pick"),
        Segment(arm(above), 0.7, 0.15, "lift"),
        Segment(look(-6, 29), 0.8, 0.4, "book"),
        Segment(arm(high), 1.2, 0.2, "carry"),
        Segment(arm(place), 0.65, 0.65, "place"),
        Segment(arm(high), 0.65, 0.7, "verify"),
        Segment(arm(fold), 1.8, 0.1, "back"),
        Segment({**rest, **look(0, 0)}, 1.9, 0.1, "stow"),
    ]
    plan = plan_motion({j.slot: float(q[j.slot]) for j in JOINTS}, segments)
    report = SelfCollisionChecker(sim.r1).check(plan["frames"], q)
    if not report["ok"]:
        raise ValueError(report["violation"])
    return plan


def _desktop(layout: dict, dt: float):
    """每件文具都有自由关节，只有桌板固定。与 R1 分开编译，保持原 body 编号不变。"""
    spec = mujoco.MjSpec()
    spec.option.timestep = dt
    # 防止静置的圆柱笔因软接触微滑，在十几秒的展示中持续滚动。
    spec.option.cone = mujoco.mjtCone.mjCONE_ELLIPTIC
    spec.option.noslip_iterations = 2
    masses = {"pen": 0.019, "eraser": 0.031, "book": 0.27, "table": 7.5}
    for name, mass in masses.items():
        if name == "table":
            pos, size = layout["table"]["pos"], layout["table"]["size"]
        else:
            pos, size = layout["poses"][name][:3], _SIZE[name]
        body = spec.worldbody.add_body(name=name, pos=pos)
        if name != "table":
            body.add_freejoint(name=name)
        if name == "pen":
            # MuJoCo 圆柱沿本地 Z；仅转 geom，让笔身和本子都沿物体 X 轴。
            shape = dict(type=mujoco.mjtGeom.mjGEOM_CYLINDER, size=[size[1]/2, size[0]/2, 0],
                         quat=[math.sqrt(0.5), 0, math.sqrt(0.5), 0])
        else:
            shape = dict(type=mujoco.mjtGeom.mjGEOM_BOX, size=np.array(size) / 2)
        body.add_geom(name=name + "_visual", group=2, contype=0, conaffinity=0, mass=0, density=0, **shape)
        body.add_geom(name=name, group=3, mass=mass, condim=6, friction=[0.8, 0.005, 0.001],
                      rgba=[0.25, 0.55, 0.9, 0.45], solref=[0.007, 1], **shape)
    model = spec.compile()
    return model, mujoco.MjData(model)


def _touching(model, data, a: str, b: str) -> bool:
    pair = {model.geom(a).id, model.geom(b).id}
    return any(c.efc_address >= 0 and set(c.geom) == pair for c in data.contact)


def _placed(model, data, item: str) -> bool:
    """实测接触、完整投影是否落在封面内，以及书和文具是否均已静止。"""
    book, obj = data.body("book"), data.body(item)
    world_to_book = book.xmat.reshape(3, 3).T
    offset = world_to_book @ (obj.xpos - book.xpos)
    rot = world_to_book @ obj.xmat.reshape(3, 3)
    half = np.array(_SIZE["book"]) / 2
    if item == "pen":
        axis = np.abs(rot[:, 0])
        extent = (axis * _SIZE[item][0] + np.sqrt(np.maximum(0, 1 - axis**2)) * _SIZE[item][1]) / 2
    else:
        extent = np.abs(rot) @ np.array(_SIZE[item]) / 2
    if np.any(np.abs(offset[:2]) + extent[:2] > half[:2]) or abs(offset[2] - extent[2] - half[2]) > 0.001:
        return False
    for name in (item, "book"):
        v = data.joint(name).qvel
        if np.linalg.norm(v[:3]) > 0.002 or np.linalg.norm(v[3:]) > 0.03:
            return False
    return _touching(model, data, item, "book") and _touching(model, data, "book", "table")


def build_rollout(item: str) -> dict:
    """只接受两个内置案例；约 25 Hz 采样，可直接序列化。不要在网页事件循环里同步调用。"""
    if item not in ("pen", "eraser"):
        raise ValueError("桌面仿真仅支持把蓝笔或粉色橡皮放到黄本子上")
    layout = scene_layout()
    sim = Simulator(load_r1())  # 不启动线程，不读写展台交互实例
    dt = sim.model.opt.timestep
    model, data = _desktop(layout, dt)
    warmup = round(0.6 / dt)
    for _ in range(warmup):
        sim.step()
    mujoco.mj_step(model, data, nstep=warmup)
    plan = _plan(sim, item)
    hz = plan["frame_hz"]
    substeps = round(1 / (dt * hz))
    stride = round(hz / 25)
    ends = {s["label"]: s["frames"][1] for s in plan["segments"]}
    # 从规划完成后的段边界取时间，限速使动作变长时，手指和物体仍同步。
    boundaries = [ends[k] for k in ("locate", "lift", "book", "place", "verify")]
    close = ends["pick"]
    release = ends["place"] - round(0.25 * hz)
    curl = round(0.4 * hz)
    wrist = sim.data.body("right_wrist_roll_link")
    joint = data.joint(item)
    local = None
    frames = []
    landing_checks = []
    for i, cmd in enumerate(plan["frames"]):
        step = int(np.searchsorted(boundaries, i))
        grip = max(0, min(1, 1 + (i - close) / curl, 0.5 + (release - i) / curl))
        if i == release:
            release_z = float(joint.qpos[2])
        sim.receive_arm_sdk(cmd["msg"])
        for _ in range(substeps):
            sim.step()
            if close <= i < release:
                rot = wrist.xmat.reshape(3, 3)
                if local is None:
                    # 只在实测掌心接近文具且物体还在桌上时绑定，保留原偏移，不瞬移。
                    previous = joint.qpos[:3].copy()
                    local = rot.T @ (previous - wrist.xpos)
                    error = float(np.linalg.norm(local - _TCP))
                    if error > 0.01 or not _touching(model, data, item, "table"):
                        raise ValueError("抓取失败：手掌与物体未对准或物体已不在桌面上")
                    attitude = joint.qpos[3:].copy()
                    initial_z = float(previous[2])
                center = wrist.xpos + rot @ local
                joint.qpos[:3], joint.qpos[3:] = center, attitude
                joint.qvel[:3], joint.qvel[3:] = (center - previous) / dt, 0
                previous = center
            # 释放之后不再干预自由体，包括速度；接触与落点完全由物理步进产生。
            mujoco.mj_step(model, data)
        if i == ends["lift"]:
            lift = float(joint.qpos[2] - initial_z)
            if lift < 0.06 or _touching(model, data, item, "table"):
                raise ValueError("抓取失败：物体没有离开桌面")
        if i % stride:
            continue
        # 检查阶段末尾和收手后均要求连续 0.4 秒通过，不能用绑定时的位置判定。
        if any(end - curl <= i <= end for end in (ends["verify"], plan["n_frames"] - 1)):
            landing_checks.append(_placed(model, data, item))
        pose = sim.frame()
        q = sim.joint_angles()
        frames.append({
            "t": cmd["t"], "step": step, "grip": round(grip, 3),
            "xpos": pose["xpos"], "xquat": pose["xquat"],
            "joints_deg": {j.name: round(math.degrees(q[j.slot]), 2) for j in JOINTS},
            "objects": {key: data.joint(key).qpos.round(7).tolist() for key in _SIZE},
        })
    return {
        **layout, "frames": frames, "verified": bool(landing_checks) and all(landing_checks),
        "grasp_mode": "proximity_binding",
        "measurements": {
            "grasp_error_m": round(error, 5), "lift_m": round(lift, 5),
            "drop_m": round(release_z - float(joint.qpos[2]), 5),
        },
    }
