"""
相机几何：画面上的一个点 + 估计的距离 → 物体在上身坐标系里的位置 → 从肩膀指过去的方向（方位角、仰角）。
point_at（tools/point_at.py）用它把"模型在画面里看到的物体"换成手臂要指的方向。

为什么不能把"画面里的角度"直接当成手臂的角度：相机在头上，手臂从肩膀伸出去，两者不在同一个位置
（模型里头比右肩高约 17 cm、偏左约 9 cm）。同一个物体，离得越近，从相机看和从肩膀看的方向差得越多
（1 m 处约 10°，5 m 处约 2°），所以除了画面位置还要知道物体大概有多远。

    画面坐标 (x, y)，各 0–1000（Gemini 指物的惯例：x 从左到右，y 从上到下，和画面分辨率无关）
      │ ① 镜头模型：画面上的点 → 相机坐标系里的一条射线（r = 这个点离画面中心多远，f 由水平视场角算出）
      │      pinhole   普通镜头    tan θ = r / f
      │      fisheye   等距鱼眼    θ = r / f
      ▼
    射线（相机坐标系：x 沿光轴向前，y 向左，z 向上）
      │ ② 相机装在哪：固定在模型的某个 body 上（头），相对它的位置 + 光轴下倾角。
      │    body 的位姿用实测关节角做正运动学得到，所以转过头（look）之后也是对的
      ▼
    射线（上身坐标系）──③ 从光心沿射线走 distance_m ──▶ 物体位置 P（上身坐标系：x 前，y 左，z 上，米）
      │ ④ 从肩膀看 P：方向 = P − 肩膀位置
      ▼
    方位角、仰角（和 point_right / ik.py 同一套约定：方位角 0 = 正前方、正 = 向左；仰角 0 = 水平、正 = 向上）

相机参数见下面的 CAMERAS，按 .env 的 DEVICE 选（和 voice_chat 发给模型的画面是同一台相机）。

⚠ 两台相机的参数默认都是估计的（verified 为空），用 point_at 生成的计划会带一条警告；量过之后写进 .env 覆盖
（R1_CAMERA_* / MAC_CAMERA_*，见 _camera_from_env），警告就没了：
    r1   R1 / EDU 是双目相机。网上查到的规格（搜索摘要，引的是宇树开发者文档，原文没能打开核对）：水平 146°、竖直 124°，
         RGB 1280×720 @ 30 Hz（也有写全尺寸 1280×1080 的）。146° × 1080/1280 ≈ 123° 和竖直 124° 对得上，
         所以推测是 1280×1080 的等距鱼眼、videohub 给的 1280×720 是上下裁掉一截（水平还是 146°），这里就按这个假设。
         没核对过的：是裁剪还是压扁缩放、有没有去畸变、给的是哪只眼；安装位置是按头部网格估的（脸的前表面在头偏航轴前方 9 cm）。
         视场角差 10% 时画面边缘的物体会指偏 5° 以上，所以上真机要先用 checks/measure_camera_fov.py --r1 量
    mac  Mac 摄像头并不在机器人身上，这里假装它装在机器人头上，只用来在仿真里看"画面位置 → 手臂方向"对不对
"""
from __future__ import annotations

import math
import os
import threading
from dataclasses import dataclass, replace
from typing import Optional

import mujoco
import numpy as np


@dataclass(frozen=True)
class Camera:
    key: str                             # .env 里 DEVICE 的取值
    name: str
    lens: str                            # "pinhole"（普通镜头）| "fisheye"（等距鱼眼）
    hfov_deg: float                      # 水平视场角：过画面中心的那一行，从左边缘到右边缘
    aspect: float                        # 画面宽 / 高
    body: str                            # 相机固定在模型的哪个 body 上
    pos: tuple[float, float, float]      # 光心在这个 body 坐标系里的位置（米）：x 前，y 左，z 上
    pitch_down_deg: float = 0.0          # 光轴相对 body 的 x 轴向下倾多少度（0 = 跟着 body 水平朝前）
    verified: str = ""                   # 标定日期；空 = 没标定过，上面的数值是估计的


CAMERAS: dict[str, Camera] = {c.key: c for c in (
    Camera("r1", "R1 前置相机", lens="fisheye", hfov_deg=146.0, aspect=16 / 9,
           body="head_yaw_link", pos=(0.08, 0.0, 0.0)),
    Camera("mac", "Mac 摄像头（假装装在机器人头上）", lens="pinhole", hfov_deg=60.0, aspect=16 / 9,
           body="head_yaw_link", pos=(0.08, 0.0, 0.0)),
)}


def _env_float(name: str) -> Optional[float]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        raise ValueError(f".env 里 {name} 应该是数字，收到 {raw!r}") from None


def _env_aspect(name: str) -> Optional[float]:
    """16:9 / 4:3 / 1.7778 → 宽 / 高；没设返回 None。"""
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        if ":" in raw:
            w, h = raw.split(":", 1)
            return float(w) / float(h)
        return float(raw)
    except (ValueError, ZeroDivisionError):
        raise ValueError(f".env 里 {name} 应该写成 16:9 或 1.778 这样，收到 {raw!r}") from None


ENV_PREFIX = {"r1": "R1_CAMERA", "mac": "MAC_CAMERA"}


def _camera_from_env(key: str) -> Camera:
    """
    相机参数可以在 .env 里覆盖（用 checks/measure_camera_fov.py 量出来），前缀 R1_CAMERA / MAC_CAMERA：
        <前缀>_HFOV        水平视场角（度）。设了就当作实测值（verified），point_at 不再带"没标定"的警告
        <前缀>_LENS        镜头模型：fisheye（等距鱼眼）/ pinhole（普通镜头、或去过畸变的画面）
        <前缀>_ASPECT      画面宽:高，如 16:9、4:3
        <前缀>_PITCH_DOWN  光轴向下倾多少度（默认 0）；朝上填负数（笔记本屏幕后仰 15° 填 -15）
    每次调用都重新读环境变量：robot_view 是先 import、后 load_dotenv 的，不能在 import 时读。
    """
    base, pre = CAMERAS[key], ENV_PREFIX[key]
    hfov, aspect, pitch = _env_float(f"{pre}_HFOV"), _env_aspect(f"{pre}_ASPECT"), _env_float(f"{pre}_PITCH_DOWN")
    lens = os.getenv(f"{pre}_LENS", "").strip().lower() or base.lens
    if lens not in ("pinhole", "fisheye"):
        raise ValueError(f".env 里 {pre}_LENS 只能是 fisheye 或 pinhole，收到 {lens!r}")
    max_fov = 220.0 if lens == "fisheye" else 170.0
    if hfov is not None and not 10.0 <= hfov <= max_fov:
        raise ValueError(f".env 里 {pre}_HFOV 应在 10～{max_fov:g}° 之间（{lens}），收到 {hfov:g}")
    return replace(base, lens=lens,
                   hfov_deg=base.hfov_deg if hfov is None else hfov,
                   aspect=base.aspect if aspect is None else aspect,
                   pitch_down_deg=base.pitch_down_deg if pitch is None else pitch,
                   verified="" if hfov is None else f"{pre}_HFOV（.env）")


def active_camera() -> Camera:
    """现在用哪台相机：读 .env 的 DEVICE（mac / r1），和 voice_chat 选相机用的是同一项。"""
    key = os.getenv("DEVICE", "mac").strip().lower()
    if key not in CAMERAS:
        raise ValueError(f"没有 DEVICE={key!r} 对应的相机参数（可用：{', '.join(CAMERAS)}）")
    return _camera_from_env(key)


def _focal(cam: Camera) -> float:
    """焦距，以画面宽度为单位（画面中心到左 / 右边缘是 0.5）。"""
    half = math.radians(cam.hfov_deg) / 2
    if cam.lens == "pinhole":
        return 0.5 / math.tan(half)
    if cam.lens == "fisheye":
        return 0.5 / half
    raise ValueError(f"相机 {cam.key} 的镜头类型只能是 pinhole / fisheye，收到 {cam.lens!r}")


def ray_from_pixel(cam: Camera, x: float, y: float) -> np.ndarray:
    """画面坐标（各 0–1000）→ 相机坐标系里的单位射线（x 沿光轴向前，y 向左，z 向上）。"""
    u = x / 1000.0 - 0.5                     # 向右为正，单位：画面宽度
    v = (y / 1000.0 - 0.5) / cam.aspect      # 向下为正，换成同样以宽度为单位
    r = math.hypot(u, v)
    if r < 1e-12:
        return np.array([1.0, 0.0, 0.0])
    f = _focal(cam)
    theta = math.atan(r / f) if cam.lens == "pinhole" else r / f      # 射线和光轴的夹角
    s = math.sin(theta)
    return np.array([math.cos(theta), -s * u / r, -s * v / r])


def pixel_from_ray(cam: Camera, ray) -> Optional[tuple[float, float]]:
    """ray_from_pixel 的逆：相机坐标系里的方向 → 画面坐标 (x, y)；不在画面里（在相机后面 / 超出视场）返回 None。"""
    ray = np.asarray(ray, dtype=float)
    ray = ray / np.linalg.norm(ray)
    theta = math.acos(max(-1.0, min(1.0, float(ray[0]))))
    f = _focal(cam)
    if cam.lens == "pinhole":
        if theta >= math.pi / 2 - 1e-6:
            return None
        r = f * math.tan(theta)
    else:
        r = f * theta
    s = math.hypot(ray[1], ray[2])
    if s < 1e-12:                            # 正好沿着光轴：正前方 = 画面中心，正后方不在画面里
        return (500.0, 500.0) if ray[0] > 0 else None
    u, v = -ray[1] / s * r, -ray[2] / s * r
    x, y = (u + 0.5) * 1000.0, (v * cam.aspect + 0.5) * 1000.0
    if not (0.0 <= x <= 1000.0 and 0.0 <= y <= 1000.0):
        return None
    return x, y


def _pitch_down(deg: float) -> np.ndarray:
    """绕 y 轴（向左）转：把 x 轴（向前）往下压 deg 度。"""
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])


@dataclass
class Located:
    point: np.ndarray            # 物体位置（上身坐标系，米）
    camera_pos: np.ndarray       # 相机光心（上身坐标系，米）
    azimuth_deg: float           # 从肩膀指向物体的方向
    elevation_deg: float
    reach_m: float               # 肩膀到物体的距离


class CameraGeometry:
    """一个模型一份（自己的 MjData，只做正运动学）。"""

    def __init__(self, r1):
        self.r1 = r1
        self.m = r1.model
        self.d = mujoco.MjData(self.m)
        self._lock = threading.Lock()

    def _body(self, name: str) -> int:
        b = mujoco.mj_name2id(self.m, mujoco.mjtObj.mjOBJ_BODY, name)
        if b < 0:
            raise ValueError(f"模型里没有叫 {name!r} 的 body")
        return b

    def _poses(self, cam: Camera, q35, side: str):
        """实测关节角 → 相机朝向（3×3，列 = 相机的前 / 左 / 上）、相机光心、肩膀位置，都在上身坐标系。"""
        m, d = self.m, self.d
        d.qpos[:] = m.qpos0
        self.r1.write_joint_angles(d, np.asarray(q35, dtype=float))
        mujoco.mj_kinematics(m, d)
        torso, b = self._body("torso_link"), self._body(cam.body)
        Rt, pt = d.xmat[torso].reshape(3, 3), d.xpos[torso]
        Rb = d.xmat[b].reshape(3, 3)
        R_cam = Rt.T @ Rb @ _pitch_down(cam.pitch_down_deg)
        p_cam = Rt.T @ (d.xpos[b] + Rb @ np.asarray(cam.pos, dtype=float) - pt)
        shoulder = Rt.T @ (d.xpos[self._body(f"{side}_shoulder_pitch_link")] - pt)
        return R_cam, p_cam, shoulder

    def locate(self, cam: Camera, q35, x: float, y: float, distance_m: float, side: str = "right") -> Located:
        """
        画面上的点 (x, y)（各 0–1000）+ 物体离相机多远 → 物体位置和从 side 这边肩膀指过去的方向。
        q35 = 此刻实测的 35 个槽位关节角（头转到哪了由它决定）。
        """
        with self._lock:
            R_cam, p_cam, shoulder = self._poses(cam, q35, side)
        point = p_cam + float(distance_m) * (R_cam @ ray_from_pixel(cam, x, y))
        v = point - shoulder
        reach = float(np.linalg.norm(v))
        return Located(point=point, camera_pos=p_cam,
                       azimuth_deg=math.degrees(math.atan2(v[1], v[0])),
                       elevation_deg=math.degrees(math.asin(max(-1.0, min(1.0, v[2] / reach)))),
                       reach_m=reach)

    def project(self, cam: Camera, q35, point) -> Optional[tuple[float, float, float]]:
        """locate 的逆：上身坐标系里的一个点 → (x, y, 离相机的距离)；不在画面里返回 None。检查脚本和以后标定用。"""
        with self._lock:
            R_cam, p_cam, _ = self._poses(cam, q35, "right")
        v = np.asarray(point, dtype=float) - p_cam
        dist = float(np.linalg.norm(v))
        if dist < 1e-9:
            return None
        xy = pixel_from_ray(cam, R_cam.T @ v)
        return None if xy is None else (xy[0], xy[1], dist)
