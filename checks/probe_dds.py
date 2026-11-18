"""
真机 DDS 排查脚本：一次只加一种 DDS 实体，定位"一启动 robot_view 真机就零力矩"是哪一步触发的。

    --mode reader   只订阅 rt/lowstate（只读，和 robot_view 孪生回显一样）
    --mode writer   只创建 rt/arm_sdk 的 DataWriter，一帧都不发
    --mode both     两个都建 = robot_view DEVICE=r1 启动时做的全部 DDS 动作

任何模式都**不会调用 Write()**，不发 rt/lowcmd，不调 RPC。
不依赖 robot_view，Python 3.10 也能跑，所以可以分别用不同环境跑同一个脚本做对比：

    本项目 .venv:              .venv/bin/python -m checks.probe_dds --mode reader --iface en7
    其他环境（如原项目 .venv）: /Users/dingyuxu/unitree_mojoco/.venv/bin/python checks/probe_dds.py --mode writer --iface en7

2026-11-18 的对照结果：cyclonedds 0.10.2 → lowstate ~1 kHz、机器人不倒；cyclonedds 11.0.1 只订阅 rt/lowstate →
一帧收不到、R1 全身零力矩瘫倒。因此本项目固定用 Python 3.10 + cyclonedds==0.10.2（见 requirements.txt）。

Ctrl-C 或到 --seconds 后退出。
"""
from __future__ import annotations

import argparse
import importlib.metadata
import sys
import threading
import time


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", choices=("reader", "writer", "both"), required=True)
    p.add_argument("--iface", default="en7")
    p.add_argument("--domain", type=int, default=0)
    p.add_argument("--seconds", type=float, default=30.0)
    a = p.parse_args()

    from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelPublisher, ChannelSubscriber
    from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_, LowState_

    print(f"python {sys.version.split()[0]}  cyclonedds {importlib.metadata.version('cyclonedds')}  "
          f"mode={a.mode}  domain={a.domain}  iface={a.iface}", flush=True)

    lock = threading.Lock()
    rx = {"n": 0}

    def on_state(_msg) -> None:
        with lock:
            rx["n"] += 1

    ChannelFactoryInitialize(a.domain, a.iface)
    print(f"{time.strftime('%H:%M:%S')} DDS 已初始化", flush=True)

    sub = pub = None
    if a.mode in ("reader", "both"):
        sub = ChannelSubscriber("rt/lowstate", LowState_)
        sub.Init(on_state, 10)
        print(f"{time.strftime('%H:%M:%S')} 已订阅 rt/lowstate", flush=True)
    if a.mode in ("writer", "both"):
        pub = ChannelPublisher("rt/arm_sdk", LowCmd_)
        pub.Init()
        print(f"{time.strftime('%H:%M:%S')} 已创建 rt/arm_sdk writer（不会发送任何数据）", flush=True)

    t0 = time.monotonic()
    last = 0
    try:
        while time.monotonic() - t0 < a.seconds:
            time.sleep(1.0)
            with lock:
                n = rx["n"]
            print(f"{time.strftime('%H:%M:%S')} t={time.monotonic() - t0:4.0f}s  lowstate {n - last} Hz", flush=True)
            last = n
    except KeyboardInterrupt:
        pass
    finally:
        if pub is not None:
            pub.Close()
        if sub is not None:
            sub.Close()
        print("退出", flush=True)


if __name__ == "__main__":
    main()
