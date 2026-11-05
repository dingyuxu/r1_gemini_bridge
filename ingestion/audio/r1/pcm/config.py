"""
R1 麦克风原始音频（UDP 组播）参数。

来源：宇树文档——麦克风处于"唤醒模式"时（APP 或遥控器切换），机器人向组播地址
239.168.123.161:5555 输出降噪后的音频，格式 单通道 / 16 kHz / 16-bit PCM。
"""
from __future__ import annotations

# 组播组地址与端口（机器人固件固定值）
GROUP_IP = "239.168.123.161"
PORT = 5555

# 机器人网段前缀。加入组播时需要指明用哪块网卡收，这里按 IP 前缀在本机网卡里找
# （与 ROBOT_IFACE 指向同一块网卡；用前缀而不是网卡名是为了跨 macOS/Linux 都能工作）
ROBOT_SUBNET_PREFIX = "192.168.123."

# 音频格式（固件固定；恰好等于 Gemini 要求的输入格式，不需要重采样）
SAMPLE_RATE = 16000
MIME_TYPE = f"audio/pcm;rate={SAMPLE_RATE}"

# 单个 UDP 包的接收缓冲。必须 >= 固件实际包大小，否则 recvfrom 会静默截断（丢掉尾部音频）。
# 用 UDP 理论上限，recvfrom 只拷贝实际到达的字节数，大 buffer 没有额外开销。
# 实测 2026-11-05：首包 4096 字节（≈128 ms），当时 buffer 恰好也是 4096，真实大小待 check_r1_mic.py 复测
RECV_BUF_BYTES = 65535

# 事件循环内的待发队列上限（包数）。超过说明发送侧卡住，丢新包保实时
QUEUE_MAX_PACKETS = 200

# 启动后多久没收到任何包就打一条警告（秒）。最常见原因：麦克风没切到唤醒模式
NO_DATA_WARN_S = 5.0
