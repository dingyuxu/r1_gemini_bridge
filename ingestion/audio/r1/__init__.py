"""
R1 机器人麦克风输入，两种来源二选一（.env 的 R1_MIC）：

    pcm/  原始音频：麦克风在"唤醒模式"下固件以 UDP 组播发出 16 kHz PCM，直接流给 Gemini，
          由 Gemini 做 VAD / 识别 / 打断。与 ingestion.audio.mac 走同一条 pump_pcm_to_gemini 路径。（默认）
    dds/  固件 ASR 文字：订阅 DDS 话题 rt/audio_msg，把识别好的整句文字作为用户轮次发给 Gemini。
          不依赖唤醒模式，但 Gemini 听不到声音本身，打断/半双工只能在本地判断。（fallback）

两者不要同时启用，否则一句话会进 Gemini 两遍。
"""
