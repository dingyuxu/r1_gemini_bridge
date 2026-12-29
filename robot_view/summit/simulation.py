"""展台的本机 R1 仿真。只向进程内的 Simulator 送帧，不接真机、摄像头或文件存储。"""
from __future__ import annotations

import asyncio
import math
import os
import threading
import time
from concurrent.futures import Future

from ..execution.config import START_POSE_TOL_DEG
from ..model import load_r1
from ..motion.collision import SelfCollisionChecker
from ..motion.joints import BY_NAME, JOINTS
from ..motion.planner import Segment, plan_motion
from ..scene_export import export_scene
from ..sim.simulator import Simulator
from ..tools import TOOLS, plan_tool


# 只接受这些工具的必填数字参数；不开放时长、调试工具、任意关节或底层报文。
_PARAMS = {name: {p.name: p for p in TOOLS[name].params if p.required}
           for name in ("look", "point_right", "point_at")}
_PARAMS.update(nod={}, wave={})


def _validate(name: str, args: dict) -> None:
    if not isinstance(name, str) or name not in _PARAMS:
        raise ValueError("不支持该仿真动作，可用：" + "、".join(_PARAMS))
    params = _PARAMS[name]
    if not isinstance(args, dict) or args.keys() != params.keys():
        raise ValueError(f"{name} 的参数必须是：{', '.join(params) if params else '空对象'}")
    for key, p in params.items():
        value = args[key]
        if type(value) not in (int, float) or not p.minimum <= value <= p.maximum:
            raise ValueError(f"{key} 应为 {p.minimum:g}～{p.maximum:g}{p.unit} 之间的数字")
    # point_at 只用相机几何，不打开摄像头。防止主进程未固定 DEVICE 时误选 R1 的鱼眼参数。
    if name == "point_at" and os.getenv("DEVICE", "mac").strip().lower() != "mac":
        raise ValueError("展台仅支持 Mac 相机投影，请使用 DEVICE=mac 启动")


def _gesture(name: str, q) -> list[Segment]:
    if name == "nod":
        return [Segment({"head_pitch": math.radians(pitch)}, 0.38, 0.08)
                for pitch in (19, 0, 19, 0)]

    # 右肘朝前外侧，前臂向上；让上臂内外旋两次，再按关节限速放下手臂。
    up = {"right_shoulder_pitch": math.radians(-88), "right_shoulder_roll": math.radians(-36),
          "right_shoulder_yaw": math.radians(-18), "right_elbow": math.radians(-5)}
    rest = {joint: float(q[BY_NAME[joint].slot]) for joint in up}
    return [Segment(up, 2.0, 0.1),
            *(Segment({"right_shoulder_yaw": math.radians(yaw)}, 0.68, 0.08)
              for yaw in (18, -18, 18, -18)),
            Segment(rest, 2.0)]


def build_hand_motion() -> dict:
    """猜拳共用一条离线手臂轨迹。手指只有显示模型，由浏览器在最后一拍决定手形。"""
    sim = Simulator(load_r1())  # 不启动线程，也不接管其他观众正在操作的实时 R1。
    dt = sim.model.opt.timestep
    for _ in range(round(0.6 / dt)):
        sim.step()
    q = sim.joint_angles()
    arm = ('right_shoulder_pitch', 'right_shoulder_roll', 'right_shoulder_yaw', 'right_elbow', 'right_wrist_roll')
    rest = {name: float(q[BY_NAME[name].slot]) for name in arm}

    # 屈肘、掌心朝前，握拳上下摇两次，再向观众亮手。角度单位为度。
    up = dict(zip(arm, map(math.radians, (-58, -26, -28, -30, -77))))
    down = {"right_shoulder_pitch": math.radians(-44), "right_elbow": math.radians(-18)}
    show = {"right_shoulder_pitch": math.radians(-53), "right_elbow": math.radians(-22)}
    segments = [Segment(up, 1.5, 0.06)]
    for _ in range(2):
        segments.extend([Segment(down, 0.26), Segment(up, 0.26, 0.06)])
    segments.extend([Segment(show, 0.25, 1.85, 'show'), Segment(rest, 1.4, label='rest')])
    plan = plan_motion({j.slot: float(q[j.slot]) for j in JOINTS}, segments)
    report = SelfCollisionChecker(sim.r1).check(plan['frames'], q)
    if not report['ok']:
        raise ValueError(report['violation'])

    # 按规划后的实际时刻切换手形；关节限速延长动作时，手指也不会抢拍。
    hz = plan['frame_hz']
    starts = {s['label']: s['frames'][0] / hz for s in plan['segments']}
    substeps = round(1 / (dt * hz))
    stride = round(hz / 25)
    frames = []
    for i, cmd in enumerate(plan['frames']):
        sim.receive_arm_sdk(cmd['msg'])
        for _ in range(substeps):
            sim.step()
        if i % stride == 0 or i == plan['n_frames'] - 1:
            angles = sim.joint_angles()
            frames.append({**sim.frame(), 't': cmd['t'],
                           'joints_deg': {j.name: round(math.degrees(angles[j.slot]), 2) for j in JOINTS}})
    return {'frames': frames, 'show_s': starts['show'], 'rest_s': starts['rest']}


class SummitSimulation:
    """物理线程持续运行；同一时间只允许一个动作规划、播放或平滑释放。"""

    def __init__(self):
        self.r1 = load_r1()
        self.sim = Simulator(self.r1)
        self.scene = export_scene(self.r1.model)
        self._checker = SelfCollisionChecker(self.r1)
        self._names = {j.slot: j.name for j in JOINTS}
        self._lock = threading.Lock()
        self._running = False
        self._motion = ""
        self._cancel = threading.Event()
        self._worker: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            self.sim.start()
            self._running = True

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._cancel.set()
            worker = self._worker
        if worker:
            worker.join()  # 先让最后一帧的权重平滑归零，再停物理线程
        self.sim.stop()

    def abort(self) -> bool:
        """停止规划或转入平滑释放；释放完成前仍忙。"""
        with self._lock:
            self._cancel.set()
            return self._worker is not None

    def frame(self) -> dict:
        frame = self.sim.frame()
        q = self.sim.joint_angles()
        frame["joints_deg"] = {j.name: round(math.degrees(q[j.slot]), 2) for j in JOINTS}
        with self._lock:
            frame["motion"] = self._motion
        return frame

    def _plan(self, name: str, args: dict) -> dict:
        q = self.sim.joint_angles()
        if name in ("nod", "wave"):
            plan = plan_motion({j.slot: float(q[j.slot]) for j in JOINTS}, _gesture(name, q))
            report = self._checker.check(plan["frames"], q)
            if not report["ok"]:
                raise ValueError(report["violation"])
            plan["effective"] = {"count": 2}
        else:
            plan = plan_tool(name, args, q, self._names, self._checker)
        now = self.sim.joint_angles()
        if any(abs(math.degrees(now[j.slot] - q[j.slot])) > START_POSE_TOL_DEG for j in JOINTS):
            raise ValueError("仿真姿态在规划时发生了变化，请等站稳后重试")
        return plan

    async def execute(self, name: str, args: dict) -> dict:
        """等待规划和检查，启动播放即返回；取消请求时只中止这次动作。"""
        _validate(name, args)
        ready = Future()
        cancel = threading.Event()
        with self._lock:
            if not self._running:
                raise ValueError("仿真尚未启动")
            if self._worker is not None:
                raise ValueError("仿真正在执行其他动作，请等动作结束后再试")
            worker = threading.Thread(target=self._run, args=(name, dict(args), cancel, ready),
                                      name="summit-motion", daemon=True)
            self._cancel = cancel
            try:
                worker.start()
            except RuntimeError:
                raise ValueError("暂时无法启动仿真动作，请稍后重试") from None
            self._worker = worker
        try:
            return await asyncio.wrap_future(ready)
        except asyncio.CancelledError:
            cancel.set()
            raise

    def _run(self, name: str, args: dict, cancel: threading.Event, ready: Future) -> None:
        # 规划和播放在同一线程，stop() 可等待它完全结束；未通过检查不向网页广播动作名。
        error = None
        try:
            if not ready.set_running_or_notify_cancel():
                return
            plan = self._plan(name, args)
            with self._lock:
                if cancel.is_set():
                    raise ValueError("已中止仿真动作")
                self._motion = name
            ready.set_result({"name": name, "duration_s": plan["duration_s"], "effective": plan["effective"],
                              "warnings": plan["warnings"]})
            self._play(plan, cancel)
        except Exception as exc:
            if ready.done():  # 已开始播放，不能再通过本次请求返回错误
                raise
            error = exc if isinstance(exc, ValueError) else ValueError("仿真动作规划失败，请稍后重试")
        finally:
            with self._lock:
                self._motion = ""
                self._worker = None
        if error is not None:  # 先释放忙碌状态，再通知调用方可以重试
            ready.set_exception(error)

    def _play(self, plan: dict, cancel: threading.Event) -> None:
        """正常和中止都复用规划器的 release 权重曲线；中止时保持最后已发出的目标角。"""
        period = 1.0 / plan["frame_hz"]
        deadline = time.monotonic()
        last = None
        for frame in plan["frames"]:
            msg = frame["msg"]
            if cancel.is_set():
                if last is None:
                    break
                if frame["phase"] != "release":
                    continue
                msg = {**last, "mode_pr": msg["mode_pr"]}
            self.sim.receive_arm_sdk(msg)
            last = msg
            now = time.monotonic()
            # 避免电脑休眠或严重卡顿后突发补发大量过期帧。
            deadline = max(deadline, now - period) + period
            time.sleep(deadline - now)
