"""检查 R1 麦克风链路：订阅内置 ASR 结果话题 (rt/audio_msg, std_msgs String JSON)，并列出所有在线 DDS 话题。
用法: .venv/bin/python check_r1_mic.py [监听秒数，默认 10]
对着机器人说几句话，应该看到识别出的文字。
"""
import json
import os
import sys
import time

from dotenv import load_dotenv

load_dotenv(".env")
IFACE = os.getenv("ROBOT_IFACE", "en7")
from ingestion.audio.r1.dds import config as asr_config  # noqa: E402

TOPIC = os.getenv("R1_MIC_TOPIC", asr_config.TOPIC)
SECS = float(sys.argv[1]) if len(sys.argv) > 1 else 10.0

from unitree_sdk2py.core.channel import ChannelFactoryInitialize, ChannelSubscriber  # noqa: E402
from unitree_sdk2py.idl.std_msgs.msg.dds_ import String_  # noqa: E402

ChannelFactoryInitialize(0, IFACE)

# 1) 列出 DDS 上所有发布者话题（确认机器人在线、voice/videohub 服务是否存在）
try:
    from cyclonedds.domain import DomainParticipant
    from cyclonedds.builtin import BuiltinDataReader, BuiltinTopicDcpsPublication
    dp = DomainParticipant(0)
    rd = BuiltinDataReader(dp, BuiltinTopicDcpsPublication)
    time.sleep(2.0)
    topics = sorted({s.topic_name for s in rd.take(N=500)})
    print(f"[DDS] 在线发布话题 {len(topics)} 个:")
    for t in topics:
        mark = "  <== 音频/ASR" if any(k in t.lower() for k in ("audio", "mic", "voice", "sound")) else ""
        print("   ", t, mark)
    if not topics:
        print("   (空) —— 网卡名不对或机器人不在线？检查 ROBOT_IFACE 和 ping")
except Exception as e:
    print("[DDS] 话题枚举失败:", e)

# 2) 订阅 ASR 文字
stats = {"n": 0, "last_index": -1}


def cb(msg: String_):
    try:
        d = json.loads(msg.data)
    except Exception:
        print(f"  (非 JSON) {msg.data[:80]!r}")
        return
    idx = d.get("index", -1)
    if idx == stats["last_index"]:
        return
    stats["last_index"] = idx
    stats["n"] += 1
    print(f"  🎤 #{idx} text={d.get('text')!r} conf={d.get('confidence')} lang={d.get('language')} angle={d.get('angle')}")


print(f"\n[MIC] 订阅 {TOPIC}，监听 {SECS:.0f}s，请对着机器人说话 ...")
sub = ChannelSubscriber(TOPIC, String_)
sub.Init(cb, 10)
time.sleep(SECS)
sub.Close()

if stats["n"] == 0:
    print("❌ 没有收到任何 ASR 结果。请确认：机器人 voice 服务已启动、离麦克风足够近、ROBOT_IFACE 正确。")
else:
    print(f"✅ 收到 {stats['n']} 条识别结果，麦克风链路正常。")
