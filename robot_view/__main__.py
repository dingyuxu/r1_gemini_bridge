"""
入口：.venv/bin/python -m robot_view，然后浏览器打开 http://127.0.0.1:8010/

按 .env 里唯一的开关 DEVICE 决定画面上的关节状态从哪来（同一时间只有一种模式生效）：

    DEVICE=mac  本地仿真：后台物理线程每 2 ms mj_step 一次，运控替身（sim/stand_in.py）让 R1 像真机在 FSM 811
                下那样站着；网页通过 WebSocket 每秒收约 30 帧位姿，画面是"活的"
    DEVICE=r1   数字孪生：读真机状态还没做（以后放 twin/），暂时显示一帧静止站姿，不跑物理

两种模式都有动作审核页面 /review（actions/，共用）：生成 look 计划 → 存盘 →（审核）→ 发送。
区别只在"发给谁"：mac 发给仿真；r1 不发送（对真机只读），只能生成、存盘、查看。

    load_r1()                 assets/r1/scene_sim.xml → MjModel + 槽位表（model.py）
       │
    mac: Simulator            place_standing（站姿 + 贴地）→ 物理线程开始跑（sim/simulator.py）
    r1 : place_standing       只摆一次姿势，get_frame 永远返回这一帧（pose.py）
       │
    ActionManager             deliver / get_joint_angles 按模式不同（actions/manager.py）
       │
    create_app(get_frame)     HTTP + WebSocket 服务（server.py）+ 审核接口，监听 ROBOT_VIEW_HOST:ROBOT_VIEW_PORT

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
from .actions.arm_sdk import ARM_SDK_SLOTS
from .actions.manager import ActionManager
from .actions.review_api import build_review_router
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
        # 动作：起始姿势读仿真实测，报文交给仿真里的运控替身
        deliver, get_joint_angles = sim.receive_arm_sdk, sim.joint_angles
        target, pose_source = "本地仿真", "仿真实测"
        log.info("DEVICE=mac：本地仿真，运控替身保持站立（FSM 811 的简化版）")
    else:
        data = mujoco.MjData(m)
        place_standing(r1, data)
        static_frame = {"t": 0.0, "rtf": 0.0, **body_poses(data)}
        get_frame, mode = (lambda: static_frame), "static"
        # 动作：能生成、存盘、审核，但不发送（对真机只读）；真机状态没接入前，起始姿势先用静态站姿
        static_q = r1.read_joint_angles(data)
        deliver, get_joint_angles = None, (lambda: static_q.copy())
        target, pose_source = "真机（未启用：对真机只读）", "静态站姿（真机 rt/lowstate 尚未接入）"
        log.warning("DEVICE=r1：数字孪生（读真机状态）还没做，先显示静止站姿；要看本地仿真请设 DEVICE=mac")

    actions = ActionManager(deliver=deliver, get_joint_angles=get_joint_angles,
                            joint_names={s: r1.slots[s].actuator for s in ARM_SDK_SLOTS},
                            target=target, pose_source=pose_source)
    log.info("动作审核页面 http://%s:%d/review（发送目标：%s；下发前人工审核：%s；计划文件存于 %s）",
             host, port, target, "开" if actions.review else "关", actions.plan_dir)

    app = create_app(m, export_scene(m), get_frame, mode)
    app.include_router(build_review_router(actions))
    log.info("🌐 浏览器打开 http://%s:%d/（Ctrl-C 退出）", host, port)
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        actions.shutdown()      # 正在发送的话先平滑释放（需要仿真还在跑），再停物理线程
        if sim:
            sim.stop()


if __name__ == "__main__":
    main()
