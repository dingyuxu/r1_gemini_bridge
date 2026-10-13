"""检测 R1 是否通过 DDS 广播麦克风音频 (rt/audio_msg)，并顺便列出所有在线话题。
用法: .venv/bin/python check_r1_mic.py [监听秒数]
"""
import os, sys, time
import numpy as np
from dotenv import load_dotenv

load_dotenv(".env")
IFACE = os.getenv("ROBOT_IFACE", "en7")
TOPIC = os.getenv("R1_MIC_TOPIC", "rt/audio_msg")
SECS = float(sys.argv[1]) if len(sys.argv) > 1 else 4.0

from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber
from unitree_sdk2py.idl.unitree_go.msg.dds_ import AudioData_

ChannelFactoryInitialize(0, IFACE)

# 1) 列出 DDS 上所有发布者话题（看看有没有音频相关的）
try:
    from cyclonedds.domain import DomainParticipant
    from cyclonedds.builtin import BuiltinDataReader, BuiltinTopicDcpsPublication
    dp = DomainParticipant(0)
    rd = BuiltinDataReader(dp, BuiltinTopicDcpsPublication)
    time.sleep(2.0)
    topics = sorted({s.topic_name for s in rd.take(N=500)})
    print(f"[DDS] 在线发布话题 {len(topics)} 个:")
    for t in topics:
        mark = "  <== 音频?" if any(k in t.lower() for k in ("audio", "mic", "voice", "sound")) else ""
        print("   ", t, mark)
except Exception as e:
    print("[DDS] 话题枚举失败:", e)

# 2) 订阅 rt/audio_msg 统计
stats = {"n": 0, "bytes": 0, "first": None, "last": None, "rms": []}

def cb(msg: AudioData_):
    now = time.monotonic()
    stats["n"] += 1
    stats["bytes"] += len(msg.data)
    stats["first"] = stats["first"] or now
    stats["last"] = now
    if stats["n"] <= 3:
        print(f"  frame#{stats['n']} time_frame={msg.time_frame} bytes={len(msg.data)}")
    if len(msg.data) >= 2:
        x = np.frombuffer(bytes(msg.data), dtype=np.int16).astype(np.float32)
        stats["rms"].append(float(np.sqrt(np.mean(x * x))))

print(f"\n[MIC] 订阅 {TOPIC}，监听 {SECS:.0f}s，请对着机器人说话 ...")
sub = ChannelSubscriber(TOPIC, AudioData_)
sub.Init(cb, 50)
time.sleep(SECS)

if stats["n"] == 0:
    print("❌ 没有收到任何音频帧。R1 可能没有广播麦克风数据，或话题名不同（看上面的话题列表）。")
else:
    dur = max(stats["last"] - stats["first"], 1e-3)
    bps = stats["bytes"] / dur
    print(f"✅ 收到 {stats['n']} 帧, {stats['bytes']} 字节, {stats['n']/dur:.1f} 帧/s, {bps:.0f} B/s")
    print(f"   推算采样率: 16-bit 单声道≈{bps/2:.0f} Hz | RMS 范围 {min(stats['rms']):.0f}~{max(stats['rms']):.0f}（说话时应明显变大）")
