"""检查本地仿真（DEVICE=mac 的那条路）：不开网页、不开线程，直接循环调用 Simulator.step()，比实时快几十倍。三步：
  1) 对照组：电机不出力、不扶正，3 秒内应该瘫倒——证明下面的"站住"判据确实能分辨出倒没倒
  2) 运控替身（关节 PD + 骨盆扶正力矩）跑 10 秒仿真：骨盆不倾斜、不下沉、不乱跑，关节停在站姿附近
  3) 速度：一秒能算多少步，够不够实时（500 步/秒）
用法: .venv/bin/python -m checks.check_sim（在仓库根目录）
全部通过时最后一行是"✅ 全部通过"，退出码 0；否则对应那条打 ❌，退出码 1。
"""
import math
import sys
import time

import mujoco
import numpy as np

from robot_view.model import load_r1
from robot_view.pose import stand_pose_by_slot
from robot_view.sim import config as sim_config
from robot_view.sim.simulator import Simulator

failed = 0


def check(desc: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  {'✅' if ok else '❌'} {desc}" + (f"  —— {detail}" if detail else ""))


def tilt_deg(qpos) -> float:
    """骨盆偏离竖直的角度：四元数 (w,x,y,z) 下，机身 z 轴和世界 z 轴的夹角。"""
    x, y = qpos[4], qpos[5]
    return math.degrees(math.acos(max(-1.0, min(1.0, 1 - 2 * (x * x + y * y)))))


def run(sim: Simulator, seconds: float, stand_in: bool) -> dict:
    """从复位状态跑 seconds 秒仿真，记录过程中的最坏情况。stand_in=False 时电机不出力、不扶正。"""
    sim.reset()
    d = sim.data
    z0, xy0 = float(d.qpos[2]), d.qpos[:2].copy()
    worst_tilt = worst_sink = 0.0
    real = [s for s in sim.r1.slots if not s.placeholder]
    target = stand_pose_by_slot()
    for _ in range(round(seconds / sim.model.opt.timestep)):
        if stand_in:
            sim.step()
        else:   # 对照组：跳过运控替身，ctrl 和外力都是 0，只剩重力和地面
            d.ctrl[:] = 0.0
            d.xfrc_applied[:] = 0.0
            mujoco.mj_step(sim.model, d)
        worst_tilt = max(worst_tilt, tilt_deg(d.qpos))
        worst_sink = max(worst_sink, z0 - float(d.qpos[2]))
    q = sim.r1.read_joint_angles(d)
    err = max(abs(q[s.slot] - target[s.slot]) for s in real)
    return {
        "t": float(d.time), "tilt": worst_tilt, "sink": worst_sink, "z": float(d.qpos[2]), "z0": z0,
        "drift": float(np.linalg.norm(d.qpos[:2] - xy0)), "joint_err": math.degrees(err),
        "finite": bool(np.isfinite(d.qpos).all()),
    }


sim = Simulator(load_r1())
print(f"[仿真] 步长 {sim.model.opt.timestep * 1000:.1f} ms；初始骨盆高度 {sim.data.qpos[2]:.3f} m")

print("\n[1] 对照组：电机不出力、不扶正，跑 3 s")
r = run(sim, 3.0, stand_in=False)
print(f"     骨盆高度 {r['z0']:.3f} → {r['z']:.3f} m，最大倾斜 {r['tilt']:.0f}°")
check("机器人瘫倒了（最大倾斜 > 45° 或骨盆下沉 > 0.2 m）", r["tilt"] > 45 or r["sink"] > 0.2)

print("\n[2] 运控替身（关节 PD + 骨盆扶正），跑 10 s")
r = run(sim, 10.0, stand_in=True)
print(f"     骨盆高度 {r['z0']:.3f} → {r['z']:.3f} m，最大倾斜 {r['tilt']:.2f}°，水平漂移 {r['drift'] * 100:.1f} cm，"
      f"末刻关节离站姿最多 {r['joint_err']:.1f}°")
check("数值正常（没有 NaN / 无穷大）", r["finite"])
check("骨盆最大倾斜 < 3°", r["tilt"] < 3, f"{r['tilt']:.2f}°")
check("骨盆下沉 < 3 cm", r["sink"] < 0.03, f"{r['sink'] * 100:.1f} cm")
check("水平漂移 < 5 cm", r["drift"] < 0.05, f"{r['drift'] * 100:.1f} cm")
check("26 个关节离站姿都 < 5°", r["joint_err"] < 5, f"最多 {r['joint_err']:.1f}°")

print("\n[3] 速度")
sim.reset()
n = 5000
t0 = time.perf_counter()
for _ in range(n):
    sim.step()
rate = n / (time.perf_counter() - t0)
need = 1 / sim_config.TIMESTEP
check(f"每秒能算的步数 > 实时所需的 {need:.0f} 步", rate > need, f"{rate:,.0f} 步/秒，约 {rate / need:.0f} 倍实时")

print()
if failed:
    print(f"❌ {failed} 条断言没过")
    sys.exit(1)
print("✅ 全部通过")
