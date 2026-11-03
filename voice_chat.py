"""
Stage 1：纯语音对话（不挂任何机器人工具）。

    DEVICE=mac   Mac 麦克风(音频流) ──► Gemini Live ──► Gemini 语音 ──► Mac 扬声器；Mac 摄像头
    DEVICE=r1    R1 麦克风 → 宇树 ASR → rt/audio_msg(文字) ──► Gemini Live ──► Gemini 语音 ──► R1 扬声器；R1 前置相机

用法:  .venv/bin/python voice_chat.py mac      # 本机测试，不连机器人
       .venv/bin/python voice_chat.py r1       # 连真机（需要 ROBOT_IFACE）
       .venv/bin/python voice_chat.py          # 不带参数 = 读 .env 的 DEVICE
       说话即可。Ctrl-C 退出。

高级：MIC_SOURCE / SPEAKER / VIDEO_SOURCE 环境变量可在 DEVICE 预设之上单独覆盖某一路，
      例如  SPEAKER=mac .venv/bin/python voice_chat.py r1   = 机器人麦克风+相机，但声音从 Mac 出。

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
import sys

import numpy as np
import sounddevice as sd
from dotenv import load_dotenv
from google.genai import types

load_dotenv(".env")
from gemini_client import make_client, model_name  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("voice")

IN_RATE = 16000    # 发给 Gemini 的采样率
OUT_RATE = 24000   # Gemini 返回语音的采样率
CHUNK_MS = 50

# ---- 设备选择 ----
# 命令行参数 > DEVICE 环境变量 > 默认 mac。预设同时决定麦克风/扬声器/摄像头三路，
# 单独的 MIC_SOURCE / SPEAKER / VIDEO_SOURCE 环境变量如果显式设置了，会覆盖预设里对应的那一路。
_DEVICE_PRESETS = {
    "mac": {"mic": "mac", "speaker": "mac", "video": "mac"},
    "r1":  {"mic": "robot_asr", "speaker": "r1", "video": "r1"},
}
DEVICE = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("DEVICE", "mac")).lower()
if DEVICE not in _DEVICE_PRESETS:
    raise SystemExit(f"用法: voice_chat.py [mac|r1]   （收到 {DEVICE!r}）")
_preset = _DEVICE_PRESETS[DEVICE]
MIC_SOURCE = os.getenv("MIC_SOURCE") or _preset["mic"]        # mac = Mac 麦克风音频 / robot_asr = 机器人内置 ASR 文字
SPEAKER = os.getenv("SPEAKER") or _preset["speaker"]          # mac = 本机扬声器 / r1 = 机器人扬声器
VIDEO_SOURCE = os.getenv("VIDEO_SOURCE") or _preset["video"]  # off / mac = Mac 摄像头 / r1 = 机器人前置相机

# 半双工：Gemini 说话时静音麦克风，防止扬声器回声被当成"插话"。
# 戴耳机时可设 HALF_DUPLEX=0 恢复随时打断。
HALF_DUPLEX = os.getenv("HALF_DUPLEX", "1") == "1"
# 播完后再静音这么久，等余音消失。R1 扬声器走网络推流有缓冲延迟，要留更久
TAIL_MS = int(os.getenv("TAIL_MS", "1500" if SPEAKER == "r1" else "400"))
VIDEO_FPS = float(os.getenv("VIDEO_FPS", "1"))   # 发给 Gemini 的帧率；1 fps 足够看懂场景，省带宽
ASR_MIN_CONF = float(os.getenv("ASR_MIN_CONF", "0.6"))
ROBOT_IFACE = os.getenv("ROBOT_IFACE", "eth0")
VOICE = os.getenv("VOICE", "Zephyr")          # Puck/Charon/Kore/Fenrir/Aoede/Leda/Orus/Zephyr
LANG = os.getenv("LANG_CODE", "cmn-CN")      # 普通话；英文用 en-US

SYSTEM_PROMPT = (
    "You are the voice of a Unitree R1 humanoid robot. "
    "Reply in Mandarin Chinese (普通话) by default; switch to English only if the user speaks English. "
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
        self.mic_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)
        self.spk_q: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.mic_device = int(os.getenv("MIC_DEVICE")) if os.getenv("MIC_DEVICE") else None
        self.speaking_until = 0.0   # 单调时钟：在此之前认为 Gemini 正在说话
        self.audio_end = 0.0        # 已排队音频预计播完的时刻（不含尾部静音）
        self.r1_speaker = None
        self.r1_asr = None

    # ---------- 麦克风 ----------
    def _mic_cb(self, indata, frames, t, status):
        pcm = (indata[:, 0] * 32767).astype(np.int16).tobytes()
        try:
            self.loop.call_soon_threadsafe(self.mic_q.put_nowait, pcm)
        except asyncio.QueueFull:
            pass

    async def mic_loop(self, session):
        muted = False
        while True:
            chunk = await self.mic_q.get()
            now_muted = HALF_DUPLEX and self.loop.time() < self.speaking_until
            if now_muted != muted:
                muted = now_muted
                print("\n🔇 (Gemini 在说话，麦克风已静音)" if muted else "\n🎤 (可以说话了)", flush=True)
            if muted:
                # 发静音帧而不是直接丢弃：保持音频流连续，服务端 VAD 不会因断流而漏掉你开口的前几百毫秒
                chunk = b"\x00" * len(chunk)
            await session.send_realtime_input(
                audio=types.Blob(data=chunk, mime_type=f"audio/pcm;rate={IN_RATE}")
            )

    async def robot_asr_loop(self, session):
        """机器人 ASR 文字 -> 作为用户轮次发给 Gemini。"""
        from r1_asr import R1Asr
        asr = R1Asr(self.loop, ROBOT_IFACE, min_confidence=ASR_MIN_CONF)
        await asyncio.to_thread(asr.start)
        self.r1_asr = asr
        print("\n🎤 (对着机器人说话)", flush=True)
        while True:
            r = await asr.queue.get()
            speaking = self.loop.time() < self.speaking_until
            if speaking and HALF_DUPLEX:
                # 机器人正在播 Gemini 的声音，ASR 听到的多半是它自己 -> 丢弃
                log.info("🔇 忽略(Gemini 说话中): %r", r.text)
                continue
            if speaking:
                # 允许打断：停掉播放，再把新话发过去
                self.spk_q.put_nowait(None)
                self.speaking_until = 0.0
                self.audio_end = 0.0
            print(f"\n🎤 你(机器人ASR, conf={r.confidence:.2f}, angle={r.angle:.0f}°): {r.text}", flush=True)
            await session.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=r.text)]),
                turn_complete=True,
            )

    # ---------- 扬声器 ----------
    def _mark_speaking(self, data: bytes):
        """估算这块音频播完的时刻，用于半双工静音。"""
        dur = len(data) / 2 / OUT_RATE
        now = self.loop.time()
        # audio_end 只累计音频本身的时长；TAIL_MS 只在最后加一次，不能每块都加
        self.audio_end = max(self.audio_end, now) + dur
        self.speaking_until = self.audio_end + TAIL_MS / 1000

    async def speaker_loop(self):
        if SPEAKER == "r1":
            await self._speaker_loop_r1()
        else:
            await self._speaker_loop_mac()

    async def _speaker_loop_mac(self):
        with sd.RawOutputStream(samplerate=OUT_RATE, channels=1, dtype="int16") as out:
            while True:
                data = await self.spk_q.get()
                if data is None:  # 打断信号：清空积压
                    while not self.spk_q.empty():
                        self.spk_q.get_nowait()
                    continue
                self._mark_speaking(data)
                await asyncio.to_thread(out.write, data)

    async def _speaker_loop_r1(self):
        from r1_audio import R1Speaker
        spk = await asyncio.to_thread(R1Speaker, ROBOT_IFACE)
        self.r1_speaker = spk
        while True:
            data = await self.spk_q.get()
            if data is None:
                while not self.spk_q.empty():
                    self.spk_q.get_nowait()
                await asyncio.to_thread(spk.stop)
                continue
            self._mark_speaking(data)
            await asyncio.to_thread(spk.play, data)

    # ---------- 视频 ----------
    def _make_camera(self):
        if VIDEO_SOURCE == "r1":
            from r1_video import R1Camera
            return R1Camera(ROBOT_IFACE, fps=max(VIDEO_FPS, 1.0))
        if VIDEO_SOURCE == "mac":
            from sensors import Camera
            return Camera(os.getenv("CAMERA_SOURCE", "0"))
        return None

    async def video_loop(self, session, cam):
        """按 VIDEO_FPS 把最新一帧 JPEG 推给 Gemini；没有新帧就不发。"""
        last = None
        sent = 0
        while True:
            await asyncio.sleep(1.0 / VIDEO_FPS)
            frame = cam.latest_jpeg()
            if not frame or frame is last:
                continue
            last = frame
            await session.send_realtime_input(video=types.Blob(data=frame, mime_type="image/jpeg"))
            sent += 1
            if sent == 1:
                log.info("📷 视频流已开始 (%s, %.1f fps, %d KB/帧)", VIDEO_SOURCE, VIDEO_FPS, len(frame) // 1024)

    # ---------- 接收 ----------
    async def receive_loop(self, session):
        while True:
            async for msg in session.receive():
                sc = msg.server_content
                if not sc:
                    continue
                if sc.interrupted:
                    log.info("⏹  你打断了它")
                    self.spk_q.put_nowait(None)
                    self.speaking_until = 0.0
                    self.audio_end = 0.0
                    continue
                if sc.input_transcription and sc.input_transcription.text:
                    print(f"\n🎤 你: {sc.input_transcription.text}", flush=True)
                if sc.output_transcription and sc.output_transcription.text:
                    print(f"🤖 Gemini: {sc.output_transcription.text}", end="", flush=True)
                if sc.model_turn and sc.model_turn.parts:
                    for p in sc.model_turn.parts:
                        if p.inline_data and p.inline_data.data:
                            self.spk_q.put_nowait(p.inline_data.data)
                gm = getattr(sc, "grounding_metadata", None)
                if gm and gm.grounding_chunks:
                    srcs = [c.web.title for c in gm.grounding_chunks if c.web and c.web.title]
                    if srcs:
                        print(f"\n🔎 来源: {', '.join(dict.fromkeys(srcs))}", flush=True)
                if sc.turn_complete:
                    print(flush=True)
                    if SPEAKER == "r1" and getattr(self, "r1_speaker", None):
                        await asyncio.to_thread(self.r1_speaker.flush)

    # ---------- 主流程 ----------
    async def run(self):
        client = make_client()
        from location import get_location
        loc = await asyncio.to_thread(get_location)
        prompt = SYSTEM_PROMPT + (" " + loc.prompt_text() if loc else "") + (VISION_PROMPT if VIDEO_SOURCE != "off" else "")
        config = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            tools=[{"google_search": {}}],  # grounding：天气、新闻等实时信息走 Google 搜索
            system_instruction=types.Content(parts=[types.Part(text=prompt)]),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            speech_config=types.SpeechConfig(
                language_code=LANG,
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
        log.info("voice=%s lang=%s half_duplex=%s speaker=%s mic=%s video=%s", VOICE, LANG, HALF_DUPLEX, SPEAKER, MIC_SOURCE, VIDEO_SOURCE)
        log.info("Connecting to %s ...", model)
        async with client.aio.live.connect(model=model, config=config) as session:
            mic = None
            tasks = [
                asyncio.create_task(self.receive_loop(session)),
                asyncio.create_task(self.speaker_loop()),
            ]
            cam = self._make_camera()
            if cam:
                cam.start()
                tasks.append(asyncio.create_task(self.video_loop(session, cam)))
            if MIC_SOURCE == "robot_asr":
                tasks.append(asyncio.create_task(self.robot_asr_loop(session)))
            else:
                mic = sd.InputStream(samplerate=IN_RATE, channels=1, dtype="float32",
                                     blocksize=IN_RATE * CHUNK_MS // 1000,
                                     device=self.mic_device, callback=self._mic_cb)
                mic.start()
                tasks.append(asyncio.create_task(self.mic_loop(session)))
            log.info("✅ 已连接。开始说话吧（Ctrl-C 退出）")
            try:
                await asyncio.gather(*tasks)
            finally:
                for t in tasks:
                    t.cancel()
                if mic:
                    mic.stop(); mic.close()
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
