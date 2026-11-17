"""检查 R1 麦克风链路，三步：
  1) 列出所有在线 DDS 话题（确认机器人在线、voice/videohub 服务存在）
  2) 监听 UDP 组播 239.168.123.161:5555 原始音频（R1_MIC=pcm 用；需麦克风处于唤醒模式）
  3) 订阅内置 ASR 结果话题 rt/audio_msg（R1_MIC=dds 用）
用法: .venv/bin/python -m checks.check_r1_mic [每步监听秒数，默认 10]（在仓库根目录）
对着机器人说几句话，第 2 步应看到持续的包计数，第 3 步应看到识别出的文字。
"""
import json
import os
import select
import socket
import sys
import time

from dotenv import load_dotenv

load_dotenv(".env")
IFACE = os.getenv("ROBOT_IFACE", "en7")
from ingestion.audio.r1.dds import config as asr_config  # noqa: E402
from ingestion.audio.r1.pcm import config as pcm_config  # noqa: E402
from ingestion.audio.r1.pcm import find_local_ip  # noqa: E402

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

# 2) 原始音频组播（R1_MIC=pcm）
print(f"\n[PCM] 监听组播 {pcm_config.GROUP_IP}:{pcm_config.PORT}，{SECS:.0f}s ...（需麦克风处于唤醒模式）")
pcm_ok = False
try:
    local_ip = find_local_ip()
    print(f"      本机收包网卡 IP: {local_ip}")
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind(("", pcm_config.PORT))
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                    socket.inet_aton(pcm_config.GROUP_IP) + socket.inet_aton(local_ip))
    pkts = nbytes = 0
    sizes = set()
    peak = 0
    deadline = time.time() + SECS
    last_print = time.time()
    while time.time() < deadline:
        r, _, _ = select.select([sock], [], [], 0.2)
        if not r:
            continue
        data, _ = sock.recvfrom(pcm_config.RECV_BUF_BYTES)
        pkts += 1
        nbytes += len(data)
        sizes.add(len(data))
        # 粗略音量：int16 绝对值峰值，用来判断是不是全零/静音
        peak = max(peak, max(abs(int.from_bytes(data[i:i + 2], "little", signed=True)) for i in range(0, len(data) - 1, 2)))
        if time.time() - last_print >= 1.0:
            print(f"      {pkts} 包 / {nbytes / 2 / pcm_config.SAMPLE_RATE:.1f} s 音频 / 峰值 {peak}")
            last_print = time.time()
    sock.close()
    if pkts == 0:
        print("❌ 没收到任何组播包。请确认：麦克风已用 APP/遥控器切到唤醒模式；网线直连；防火墙放行 UDP 5555")
    else:
        pcm_ok = True
        print(f"✅ 收到 {pkts} 包，共 {nbytes / 2 / pcm_config.SAMPLE_RATE:.1f} s 音频；包大小 {sorted(sizes)} 字节"
              f"（≈{[round(s / 2 / pcm_config.SAMPLE_RATE * 1000) for s in sorted(sizes)]} ms）；峰值 {peak}/32767")
        if peak < 500:
            print("   ⚠️  峰值很低，可能全是静音——说话时再跑一次确认")
except Exception as e:
    print("❌ 组播监听失败:", e)

# 3) ASR 文字（R1_MIC=dds）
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


print(f"\n[ASR] 订阅 {TOPIC}，监听 {SECS:.0f}s，请对着机器人说话 ...")
sub = ChannelSubscriber(TOPIC, String_)
sub.Init(cb, 10)
time.sleep(SECS)
sub.Close()

if stats["n"] == 0:
    print("❌ 没有收到任何 ASR 结果。请确认：机器人 voice 服务已启动、离麦克风足够近、ROBOT_IFACE 正确。")
else:
    print(f"✅ 收到 {stats['n']} 条识别结果，ASR 链路正常。")

print("\n建议 .env 设置: R1_MIC=" + ("pcm" if pcm_ok else "dds"))
