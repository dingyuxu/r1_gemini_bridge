"""
Stage 1：纯语音对话（不挂任何机器人工具）。

    DEVICE=mac   Mac 麦克风(音频流) ──► Gemini Live ──► Gemini 语音 ──► Mac 扬声器；Mac 摄像头
    DEVICE=r1    R1 麦克风 ──► Gemini Live ──► Gemini 语音 ──► R1 扬声器；R1 前置相机
                 R1_MIC=pcm  组播原始音频流（需麦克风处于唤醒模式；默认）
                 R1_MIC=dds  固件 ASR 文字（rt/audio_msg）

用法:  在 .env 里设置 DEVICE=mac 或 DEVICE=r1，然后
       .venv/bin/python voice_chat.py
       说话即可。Ctrl-C 退出。

验证点:
  1. 能听懂中文/英文
  2. 用语音回答（不是文字）
  3. 你插话时它会停下来听
  4. 多轮之间有记忆
"""
from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from google.genai import types

load_dotenv(".env")
from gemini_client import make_client, model_name  # noqa: E402
from ingestion.audio import PcmSource, pump_to_gemini as pump_pcm  # noqa: E402
from ingestion.audio.mac import MacMicSource  # noqa: E402
from ingestion.audio.r1.dds import R1AsrSource  # noqa: E402
from ingestion.audio.r1.dds import pump_to_gemini as pump_r1_asr  # noqa: E402
from ingestion.audio.r1.pcm import R1MicSource  # noqa: E402
from ingestion.camera.mac import MacCameraSource  # noqa: E402
from ingestion.camera.r1 import R1CameraSource  # noqa: E402
from model_output import receive_from_gemini  # noqa: E402
from model_output.audio.mac import play_to_mac_speaker  # noqa: E402
from model_output.audio.r1 import play_to_r1_speaker  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("voice")

OUT_RATE = 24000   # Gemini 返回语音的采样率

# ---- 设备选择（唯一开关：.env 里的 DEVICE）----
#   mac : Mac 麦克风(音频流) + Mac 扬声器 + Mac 摄像头
#   r1  : R1 麦克风 + R1 扬声器 + R1 前置相机
DEVICE = os.getenv("DEVICE", "mac").lower()
if DEVICE not in ("mac", "r1"):
    raise SystemExit(f".env 里 DEVICE 只能是 mac 或 r1（当前 {DEVICE!r}）")
# DEVICE=r1 时麦克风走哪条路：
#   pcm : 组播原始音频流 → Gemini 自己做 VAD/识别/打断（需麦克风处于唤醒模式）
#   dds : 固件 ASR 文字 → 整句发给 Gemini（不依赖唤醒模式，但 Gemini 听不到声音）
R1_MIC = os.getenv("R1_MIC", "pcm").lower()
if R1_MIC not in ("pcm", "dds"):
    raise SystemExit(f".env 里 R1_MIC 只能是 pcm 或 dds（当前 {R1_MIC!r}）")
# 各路输入/输出的细节参数见对应包下的 config.py：
#   ingestion/audio/{mac,r1/pcm,r1/dds}、ingestion/camera/{mac,r1}、model_output/audio/{mac,r1}

# 半双工：Gemini 说话时静音麦克风，防止扬声器回声被当成"插话"。
# 戴耳机时可设 HALF_DUPLEX=0 恢复随时打断。
HALF_DUPLEX = os.getenv("HALF_DUPLEX", "1") == "1"
# 播完后再静音这么久，等余音消失。R1 扬声器走网络推流有缓冲延迟，要留更久
TAIL_MS = int(os.getenv("TAIL_MS", "1500" if DEVICE == "r1" else "400"))
VIDEO_FPS = float(os.getenv("VIDEO_FPS", "1"))   # 发给 Gemini 的帧率；1 fps 足够看懂场景，省带宽
# 调试用：非空时把每一帧实际发给 Gemini 的 JPEG 另存到 <目录>/<启动时间>/ 下，留空不保存
VIDEO_DUMP_DIR = os.getenv("VIDEO_DUMP_DIR", "").strip()
ASR_MIN_CONF = float(os.getenv("ASR_MIN_CONF", "0.6"))
ROBOT_IFACE = os.getenv("ROBOT_IFACE", "eth0")
VOICE = os.getenv("VOICE", "Kore")          # Puck/Charon/Kore/Fenrir/Aoede/Leda/Orus/Zephyr

SYSTEM_PROMPT = (
    "You are the voice of a Unitree R1 humanoid robot. "
    "Always reply in the same language the user just spoke in this turn; "
    "detect it from the user's speech, not from this instruction or any other context. "
    "If you are not sure which language it was, ask briefly in that language. "
    "Keep answers short — one or two sentences — because you are talking out loud. "
    "Use Google Search for weather, news, prices, or anything time-sensitive instead of saying you cannot check. "
    "You cannot move yet; if asked to move, say that motion control is not connected."
)
VISION_PROMPT = (
    " You continuously receive frames from the robot's front camera. "
    "When the user asks what you see, who is there, or about objects/text in front of you, "
    "answer from the latest frame. Do not describe the camera unprompted."
)


class VoiceChat:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.spk_q: asyncio.Queue = asyncio.Queue()   # bytes 音频块 / None 打断 / TURN_END 本轮结束
        self.speaking_until = 0.0   # 单调时钟：在此之前认为 Gemini 正在说话
        self.audio_end = 0.0        # 已排队音频预计播完的时刻（不含尾部静音）
        self.pcm_mic: PcmSource | None = None     # MacMicSource 或 R1MicSource（音频流路径）
        self.r1_asr: R1AsrSource | None = None    # 固件 ASR 文字路径

    # ---------- 麦克风（半双工门控，注入给各输入源的 pump）----------
    def _is_speaking(self) -> bool:
        """Gemini 正在说话（含尾部余音）。"""
        return self.loop.time() < self.speaking_until

    def _gemini_speaking(self) -> bool:
        """半双工门控：Gemini 正在说话时为 True，输入侧据此静音/丢弃。HALF_DUPLEX=0 时恒 False。"""
        return HALF_DUPLEX and self._is_speaking()

    def _on_barge_in(self) -> None:
        """全双工下用户插话：停掉播放、解除静音，再让输入侧把新话发过去。"""
        self.spk_q.put_nowait(None)
        self.speaking_until = 0.0
        self.audio_end = 0.0

    # ---------- 扬声器 ----------
    def _mark_speaking(self, data: bytes):
        """估算这块音频播完的时刻，用于半双工静音。"""
        dur = len(data) / 2 / OUT_RATE
        now = self.loop.time()
        # audio_end 只累计音频本身的时长；TAIL_MS 只在最后加一次，不能每块都加
        self.audio_end = max(self.audio_end, now) + dur
        self.speaking_until = self.audio_end + TAIL_MS / 1000

    async def speaker_loop(self):
        if DEVICE == "r1":
            await play_to_r1_speaker(self.spk_q, ROBOT_IFACE, on_before_play=self._mark_speaking)
        else:
            await play_to_mac_speaker(self.spk_q, on_before_play=self._mark_speaking)

    # ---------- 视频 ----------
    def _make_camera(self):
        if DEVICE == "r1":
            return R1CameraSource(ROBOT_IFACE)   # 截图频率见 ingestion/camera/r1/config.py
        return MacCameraSource()

    async def video_loop(self, session, cam):
        """按 VIDEO_FPS 把最新一帧 JPEG 推给 Gemini；没有新帧就不发。"""
        last = None
        sent = 0
        dump_dir = None
        if VIDEO_DUMP_DIR:
            dump_dir = Path(VIDEO_DUMP_DIR) / datetime.now().strftime("%Y%m%d-%H%M%S")
            dump_dir.mkdir(parents=True, exist_ok=True)
            log.info("🗂  发送的视频帧将保存到 %s", dump_dir.resolve())
        while True:
            await asyncio.sleep(1.0 / VIDEO_FPS)
            frame = cam.latest_jpeg()
            if not frame or frame is last:
                continue
            last = frame
            await session.send_realtime_input(video=types.Blob(data=frame, mime_type="image/jpeg"))
            sent += 1
            if dump_dir:
                # 保存的就是刚发出去的同一份字节；文件名 = 序号_时分秒.毫秒
                name = f"{sent:05d}_{datetime.now().strftime('%H%M%S.%f')[:-3]}.jpg"
                await asyncio.to_thread((dump_dir / name).write_bytes, frame)
            if sent == 1:
                log.info("📷 视频流已开始 (%s, %.1f fps, %d KB/帧)", DEVICE, VIDEO_FPS, len(frame) // 1024)

    # ---------- 接收回调（注入给 model_output.receive_from_gemini）----------
    def _on_interrupted(self):
        """用户插话：立即解除半双工静音。（清空扬声器队列由接收器放 None 哨兵完成）"""
        self.speaking_until = 0.0
        self.audio_end = 0.0

    # ---------- 主流程 ----------
    async def run(self):
        client = make_client()
        from location import get_location
        loc = await asyncio.to_thread(get_location)
        prompt = SYSTEM_PROMPT + (" " + loc.prompt_text() if loc else "") + VISION_PROMPT
        config = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            tools=[{"google_search": {}}],  # grounding：天气、新闻等实时信息走 Google 搜索
            system_instruction=types.Content(parts=[types.Part(text=prompt)]),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            # 不设 language_code：支持多语言，让模型按每轮用户说的语言自动选择回复语言
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=VOICE)
                ),
            ),
            realtime_input_config=types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    start_of_speech_sensitivity=types.StartSensitivity.START_SENSITIVITY_HIGH,
                    end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_LOW,
                    prefix_padding_ms=300,   # 判定开口后，往前多保留 300ms，避免吞掉第一个字
                    silence_duration_ms=800,  # 静音 800ms 才算说完，避免中间停顿被截断
                )
            ),
        )
        model = model_name()
        mic_desc = f"r1/{R1_MIC}" if DEVICE == "r1" else "mac"
        log.info("device=%s mic=%s voice=%s half_duplex=%s", DEVICE, mic_desc, VOICE, HALF_DUPLEX)
        log.info("Connecting to %s ...", model)
        async with client.aio.live.connect(model=model, config=config) as session:
            tasks = [
                asyncio.create_task(receive_from_gemini(
                    session, self.spk_q,
                    on_interrupted=self._on_interrupted,
                )),
                asyncio.create_task(self.speaker_loop()),
            ]
            cam = self._make_camera()
            if cam:
                cam.start()
                tasks.append(asyncio.create_task(self.video_loop(session, cam)))
            if DEVICE == "r1" and R1_MIC == "dds":
                # 文字路径：固件 ASR → 整句发给 Gemini
                self.r1_asr = R1AsrSource(self.loop, ROBOT_IFACE, min_confidence=ASR_MIN_CONF)
                await asyncio.to_thread(self.r1_asr.start)
                tasks.append(asyncio.create_task(pump_r1_asr(
                    self.r1_asr, session,
                    is_muted=self._gemini_speaking,
                    is_speaking=self._is_speaking,
                    on_interrupt=self._on_barge_in,
                )))
            else:
                # 音频流路径：Mac 麦克风 / R1 组播麦克风 → 同一个 pump
                self.pcm_mic = R1MicSource(self.loop) if DEVICE == "r1" else MacMicSource(self.loop)
                self.pcm_mic.start()
                tasks.append(asyncio.create_task(
                    pump_pcm(self.pcm_mic, session, is_muted=self._gemini_speaking)
                ))
            log.info("✅ 已连接。开始说话吧（Ctrl-C 退出）")
            try:
                await asyncio.gather(*tasks)
            finally:
                for t in tasks:
                    t.cancel()
                if self.pcm_mic:
                    self.pcm_mic.stop()
                if cam:
                    cam.stop()
                if self.r1_asr:
                    self.r1_asr.stop()


async def _amain():
    await VoiceChat().run()


def main():
    try:
        asyncio.run(_amain())
    except KeyboardInterrupt:
        print("\n👋 bye")


if __name__ == "__main__":
    main()
