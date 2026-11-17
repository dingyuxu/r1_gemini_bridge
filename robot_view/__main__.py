"""
入口：.venv/bin/python -m robot_view，然后浏览器打开 http://127.0.0.1:8010/

按 .env 里唯一的开关 DEVICE 决定画面上的关节状态从哪来：

    DEVICE=mac  本地仿真：后台物理线程每 2 ms mj_step 一次，运控替身（sim/stand_in.py）让 R1 像真机在 FSM 811
                下那样站着；网页通过 WebSocket 每秒收约 30 帧位姿，画面是"活的"
    DEVICE=r1   数字孪生：读真机状态还没做（以后放 twin/），暂时显示一帧静止站姿，不跑物理

    load_r1()                 assets/r1/scene_sim.xml → MjModel + 槽位表（model.py）
       │
    mac: Simulator            place_standing（站姿 + 贴地）→ 物理线程开始跑（sim/simulator.py）
    r1 : place_standing       只摆一次姿势，get_frame 永远返回这一帧（pose.py）
       │
    create_app(get_frame)     HTTP + WebSocket 服务（server.py），监听 ROBOT_VIEW_HOST:ROBOT_VIEW_PORT

是独立进程，可以和 voice_chat.py 同时开；不连机器人，不发任何 DDS。
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import mujoco
import uvicorn
from dotenv import load_dotenv

from . import config
from .model import load_r1
from .pose import place_standing
from .scene_export import body_poses, export_scene
from .server import create_app

log = logging.getLogger("robot_view")


def main() -> None:
    # 和 voice_chat.py 读同一份 .env；按仓库根目录定位，从哪个目录启动都能找到。
    # 已经在命令行里设置的环境变量优先（如 DEVICE=mac .venv/bin/python -m robot_view）
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    device = os.getenv("DEVICE", "mac").lower()
    if device not in ("mac", "r1"):
        raise SystemExit(f".env 里 DEVICE 只能是 mac 或 r1（当前 {device!r}）")
    host = os.getenv("ROBOT_VIEW_HOST", config.HOST)
    port = int(os.getenv("ROBOT_VIEW_PORT", str(config.PORT)))

    r1 = load_r1()
    m = r1.model
    log.info("模型已加载：%s（body %d / 几何体 %d / 网格 %d）", config.SCENE_XML.name, m.nbody, m.ngeom, m.nmesh)

    sim = None
    if device == "mac":
        from .sim.simulator import Simulator     # 只有仿真模式才需要
        sim = Simulator(r1)
        sim.start()
        get_frame, mode = sim.frame, "sim"
        log.info("DEVICE=mac：本地仿真，运控替身保持站立（FSM 811 的简化版）")
    else:
        data = mujoco.MjData(m)
        place_standing(r1, data)
        static_frame = {"t": 0.0, "rtf": 0.0, **body_poses(data)}
        get_frame, mode = (lambda: static_frame), "static"
        log.warning("DEVICE=r1：数字孪生（读真机状态）还没做，先显示静止站姿；要看本地仿真请设 DEVICE=mac")

    app = create_app(m, export_scene(m), get_frame, mode)
    log.info("🌐 浏览器打开 http://%s:%d/（Ctrl-C 退出）", host, port)
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        if sim:
            sim.stop()


if __name__ == "__main__":
    main()
