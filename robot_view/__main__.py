"""
入口：.venv/bin/python -m robot_view，然后浏览器打开 http://127.0.0.1:8010/

目前是"最小能看到"的版本：加载模型 → 摆成真机站立姿势 → 起网页服务，浏览器里看到一台静止的 R1 站在地板上。
还没有物理、没有真机状态，所以 DEVICE=mac / r1 两种情况看到的一样。

    load_r1()                 assets/r1/scene_sim.xml → MjModel + 槽位表（model.py）
       │
    MjData                    qpos = 模型默认值 qpos0：骨盆离地 0.74 m、所有关节 0 rad（零位）
       │
    write_joint_angles        按槽位把 config.STAND_POSE 写进 qpos（只是改数组，不做计算）
       │
    mj_forward                按这组 qpos 算出每个 body 的世界位姿（xpos / xquat）——不跑物理、时间不动
       │
    放到地面上                 屈膝后脚比零位时高，把骨盆往下挪，让最低的碰撞体刚好贴地，再 mj_forward 一次
       │
    export_scene / body_poses 翻译成浏览器能用的 JSON（scene_export.py）
       │
    uvicorn + create_app      HTTP 服务（server.py），监听 ROBOT_VIEW_HOST:ROBOT_VIEW_PORT

是独立进程，可以和 voice_chat.py 同时开；不连机器人，不发任何 DDS。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import mujoco
import numpy as np
import uvicorn
from dotenv import load_dotenv

from . import config
from .model import load_r1
from .scene_export import body_poses, export_scene
from .server import create_app

log = logging.getLogger("robot_view")


def lowest_point_z(model: mujoco.MjModel, data: mujoco.MjData) -> float:
    """
    机器人身上所有碰撞体（参与接触的几何体，也就是会"踩到地"的那些）最低点的高度。
    用每个几何体的包围盒估算：中心的世界坐标 − 包围盒在竖直方向上的半高。调用前要先 mj_forward。
    R1 的最低点是脚底四个小球（每只脚 4 个，半径 1 cm）。
    """
    lowest = np.inf
    for g in range(model.ngeom):
        if model.geom_bodyid[g] == 0 or not (model.geom_contype[g] or model.geom_conaffinity[g]):
            continue   # 跳过地板（挂在 world 上）和只用于显示的几何体
        center_local, half = model.geom_aabb[g, :3], model.geom_aabb[g, 3:]
        rot = data.geom_xmat[g].reshape(3, 3)
        center_z = data.geom_xpos[g, 2] + rot[2] @ center_local
        lowest = min(lowest, center_z - np.abs(rot[2]) @ half)
    return float(lowest)


def main() -> None:
    # 和 voice_chat.py 读同一份 .env；按仓库根目录定位，从哪个目录启动都能找到
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    host = os.getenv("ROBOT_VIEW_HOST", config.HOST)
    port = int(os.getenv("ROBOT_VIEW_PORT", str(config.PORT)))

    r1 = load_r1()
    m = r1.model
    data = mujoco.MjData(m)                       # qpos = qpos0（零位）

    stand = np.zeros(config.NUM_MOTOR_SLOTS)      # 35 个槽位，没列出的保持 0
    for slot, angle in config.STAND_POSE.items():
        stand[slot] = angle
    r1.write_joint_angles(data, stand)            # 只改 qpos 里 26 个关节角
    mujoco.mj_forward(m, data)                    # 按新姿势算各 body 位置

    # 骨盆高度 qpos[2] 还是零位时的 0.74 m；屈膝后脚抬高了，整体往下挪到刚好贴地
    gap = lowest_point_z(m, data)
    data.qpos[2] -= gap
    mujoco.mj_forward(m, data)
    log.info("模型已加载：%s（body %d / 几何体 %d / 网格 %d）", config.SCENE_XML.name, m.nbody, m.ngeom, m.nmesh)
    log.info("默认姿势：真机站立姿势（config.STAND_POSE），骨盆高度 %.3f m（下移 %.1f mm 贴地）", data.qpos[2], gap * 1000)

    app = create_app(m, export_scene(m), body_poses(data))
    log.info("🌐 浏览器打开 http://%s:%d/（Ctrl-C 退出）", host, port)
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
