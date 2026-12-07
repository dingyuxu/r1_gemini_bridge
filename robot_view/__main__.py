"""
入口：.venv/bin/python -m robot_view，然后浏览器打开 http://127.0.0.1:8010/

按 .env 里唯一的开关 DEVICE 决定画面上的关节状态从哪来、动作发给谁（同一时间只有一种模式生效）：

    DEVICE=mac  本地仿真：后台物理线程每 2 ms mj_step 一次，运控替身（sim/stand_in.py）让 R1 像真机在 FSM 811
                下那样站着；动作报文发给仿真
    DEVICE=r1   数字孪生（连着真机）：订阅真机 rt/lowstate 回显姿态，不跑物理（twin/robot.py）；
                动作报文发布到真机 rt/arm_sdk（twin/sender.py），发送前和发送中做安全检查

两种模式都有动作审核页面 /review（共用）：选一个动作（tools/）填参数 → 算出全部帧（motion/）→ 存盘 →（审核）→ 发送（execution/）；网页 WebSocket 每秒约 30 帧位姿。

    load_r1()                 assets/r1/scene_sim.xml → MjModel + 槽位表（model.py）
       │
    mac: Simulator            place_standing（站姿 + 贴地）→ 物理线程开始跑（sim/simulator.py）
    r1 : R1StateSource        订阅 rt/lowstate（twin/state.py）
         ArmSdkPublisher      发布 rt/arm_sdk（twin/sender.py）
         TwinRobot            实测关节角 → 3D 姿态；动作的起始姿势和安全检查（twin/robot.py）
       │
    SelfCollisionChecker      每个计划存盘前逐帧做自碰撞检查（motion/collision.py，两种模式都开）
    ActionManager             deliver / get_joint_angles / check_safe 按模式不同（execution/manager.py）
       │
    create_app(get_frame)     HTTP + WebSocket 服务（server.py）+ 审核接口，监听 ROBOT_VIEW_HOST:ROBOT_VIEW_PORT

是独立进程，可以和 voice_chat.py 同时开。DEVICE=r1 时用 .env 的 ROBOT_IFACE 连真机（和 voice_chat.py 一样）；
真机上只发布 rt/arm_sdk 这一个话题，不发 rt/lowcmd，不调用 LocoClient / MotionSwitcher 等 RPC。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

# 和 voice_chat.py 读同一份 .env；按仓库根目录定位，从哪个目录启动都能找到。
# 已经在命令行里设置的环境变量优先（如 DEVICE=mac .venv/bin/python -m robot_view）。
# 必须在下面这些 import 之前：model_output/hand/config.py 在 import 时就读 REVO2_HOST / REVO2_DDS / REVO2_PORT，
# 晚了的话 .env 里的这几项对 robot_view 不生效（它会按"没配置"去找本机串口，真手就不会动）
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from . import config  # noqa: E402
from .execution.manager import ActionManager  # noqa: E402
from .execution.review_api import build_review_router  # noqa: E402
from .hand import HandController, build_hand_router  # noqa: E402
from .motion.collision import SelfCollisionChecker  # noqa: E402
from .motion.joints import ARM_SDK_SLOTS  # noqa: E402
from .model import load_r1  # noqa: E402
from .scene_export import export_scene  # noqa: E402
from .server import create_app  # noqa: E402

log = logging.getLogger("robot_view")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    device = os.getenv("DEVICE", "mac").lower()
    if device not in ("mac", "r1"):
        raise SystemExit(f".env 里 DEVICE 只能是 mac 或 r1（当前 {device!r}）")
    host = os.getenv("ROBOT_VIEW_HOST", config.HOST)
    port = int(os.getenv("ROBOT_VIEW_PORT", str(config.PORT)))

    r1 = load_r1()
    m = r1.model
    log.info("模型已加载：%s（body %d / 几何体 %d / 网格 %d）", config.SCENE_XML.name, m.nbody, m.ngeom, m.nmesh)

    sim = state = sender = None
    if device == "mac":
        from .sim.simulator import Simulator     # 只有仿真模式才需要
        sim = Simulator(r1)
        sim.start()
        get_frame, mode = sim.frame, "sim"
        # 动作：起始姿势读仿真实测，报文交给仿真里的运控替身
        deliver, get_joint_angles, check_safe = sim.receive_arm_sdk, sim.joint_angles, None
        target, pose_source = "本地仿真", "仿真实测"
        log.info("DEVICE=mac：本地仿真，运控替身保持站立（FSM 811 的简化版）")
    else:
        from .twin.robot import TwinRobot          # 只有孪生模式才需要（依赖 unitree_sdk2py）
        from .twin.sender import ArmSdkPublisher
        from .twin.state import R1StateSource
        iface = os.getenv("ROBOT_IFACE", "eth0")
        state = R1StateSource(iface)
        state.start()
        sender = ArmSdkPublisher(iface)
        sender.start()
        twin = TwinRobot(r1, state, sender)
        get_frame, mode = twin.get_frame, "twin"
        # 动作：起始姿势读真机实测，报文发布到真机 rt/arm_sdk，发送前 / 发送中做安全检查
        deliver, get_joint_angles, check_safe = sender.send, twin.joint_angles, twin.check_safe
        target, pose_source = f"真机 R1（rt/arm_sdk @ {iface}）", "真机实测（rt/lowstate）"
        log.warning("DEVICE=r1：数字孪生，网卡 %s；动作会发布到真机 rt/arm_sdk", iface)

    # 自碰撞检查：每个计划存盘前，用模型逐帧算手臂和身体其它部位的间隙（含 release 和中途中止的释放路径），太近就拒绝
    collision = SelfCollisionChecker(r1)
    log.info("自碰撞检查：开（手臂和身体其它部位至少留 %.0f cm，motion/collision.py）", collision.min_clearance * 100)
    actions = ActionManager(deliver=deliver, get_joint_angles=get_joint_angles,
                            joint_names={s: r1.slots[s].actuator for s in ARM_SDK_SLOTS},
                            target=target, pose_source=pose_source,
                            check_safe=check_safe, real_robot=(device == "r1"), collision=collision)
    log.info("动作审核页面 http://%s:%d/review（发送目标：%s；下发前人工审核：%s；计划文件存于 %s）",
             host, port, target, "开" if actions.review else "关", actions.plan_dir)

    hand = HandController(real_hand=(device == "r1"))
    base_get_frame = get_frame
    get_frame = lambda: {**base_get_frame(), "hand": hand.state()}  # noqa: E731

    @asynccontextmanager
    async def lifespan(_app):
        await hand.start()
        try:
            yield
        finally:
            await hand.stop()

    app = create_app(m, export_scene(m), get_frame, mode, lifespan=lifespan)
    app.include_router(build_review_router(actions))
    app.include_router(build_hand_router(hand))
    log.info("🌐 浏览器打开 http://%s:%d/（Ctrl-C 退出）", host, port)
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning")
    finally:
        actions.shutdown()      # 正在发送的话先平滑释放（仿真 / 真机连接都还在），再关掉
        if sim:
            sim.stop()
        if sender:
            sender.stop()
        if state:
            state.stop()


if __name__ == "__main__":
    main()
