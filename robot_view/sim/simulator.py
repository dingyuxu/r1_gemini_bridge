"""
本地仿真的物理循环：一个后台线程，每 2 ms 推进一次物理世界；网页服务随时来取最新一帧各 body 位姿。

    物理线程（本模块，500 Hz）                                     网页服务（asyncio，约 30 Hz）
    ─────────────────────────────────────                         ─────────────────────────────
    启动 / reset()：place_standing → 站姿 + 贴地
    循环：
      加锁 ┬ stand_in.apply(data)  读 qpos/qvel → 写 ctrl、扶正力矩
           └ mj_step(model, data)  物理：力 → 加速度 → 新 qvel、qpos，time += 2 ms
      睡到下一个 2 ms（REALTIME=True 时）                     ◀── frame()：加锁拷一份 xpos / xquat → 推给浏览器

MjData 同时被两个线程碰，所以 step() 和 frame() 都在同一把锁里；一次 mj_step 只要几十微秒，锁几乎不会等。
mj_step 自己就会算各 body 的位姿（它包含 mj_forward 的全部工作），不需要另外调 mj_forward。

step() 也可以不开线程、直接在调用方循环里调（checks/check_sim.py 就这样跑得比实时快几十倍）。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

import mujoco

from ..model import R1Model
from ..pose import place_standing
from ..scene_export import body_poses
from . import config
from .stand_in import StandIn

log = logging.getLogger("robot_view.sim")


class Simulator:
    def __init__(self, r1: R1Model):
        self.r1 = r1
        self.model = r1.model
        self.model.opt.timestep = config.TIMESTEP
        self.data = mujoco.MjData(self.model)
        self.stand_in = StandIn(r1)
        self.lock = threading.Lock()
        self.rtf = 0.0                     # 实时率：仿真时间走了多少 / 真实时间走了多少，1.0 = 和墙上时钟同步
        self._running = False
        self._thread: Optional[threading.Thread] = None
        self.reset()

    # ---------------------------------------------------------------- 状态
    def reset(self) -> None:
        """回到初始状态：站姿 + 贴地，速度清零，仿真时间归零。"""
        with self.lock:
            gap = place_standing(self.r1, self.data)
        log.info("仿真复位：站姿，骨盆高度 %.3f m（下移 %.1f mm 贴地）", self.data.qpos[2], gap * 1000)

    def step(self) -> None:
        """推进一个物理步（TIMESTEP 秒）。"""
        with self.lock:
            self.stand_in.apply(self.data)
            mujoco.mj_step(self.model, self.data)

    def frame(self) -> dict:
        """给网页的一帧：仿真时间、实时率、每个 body 的世界位姿。"""
        with self.lock:
            poses = body_poses(self.data)
            t = float(self.data.time)
        return {"t": round(t, 3), "rtf": round(self.rtf, 3), **poses}

    # ---------------------------------------------------------------- 后台线程
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="physics", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=2.0)

    def _loop(self) -> None:
        dt = self.model.opt.timestep
        log.info("物理线程启动：步长 %.1f ms，%s", dt * 1000, "按真实时间节奏" if config.REALTIME else "全速")
        next_t = time.perf_counter()
        win_t0, win_steps = next_t, 0
        while self._running:
            self.step()
            win_steps += 1
            now = time.perf_counter()
            if now - win_t0 >= 1.0:                       # 每秒更新一次实时率
                self.rtf = win_steps * dt / (now - win_t0)
                win_t0, win_steps = now, 0
            if config.REALTIME:
                next_t += dt
                delay = next_t - now
                if delay > 0:
                    time.sleep(delay)
                elif delay < -0.2:                        # 落后太多（比如电脑休眠过）就不追了，从现在重新计时
                    next_t = now
        log.info("物理线程停止")
