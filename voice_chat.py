"""
语音对话 + 机器人动作（tool call）。

    DEVICE=mac   Mac 麦克风(音频流) ──► Gemini Live ──► Gemini 语音 ──► Mac 扬声器；Mac 摄像头
    DEVICE=r1    R1 麦克风 ──► Gemini Live ──► Gemini 语音 ──► R1 扬声器；R1 前置相机
                 R1_MIC=pcm  组播原始音频流（需麦克风处于唤醒模式；默认）
                 R1_MIC=dds  固件 ASR 文字（rt/audio_msg）
    LIVE_MODEL=gemini  上面的 Gemini Live（默认）
    LIVE_MODEL=er2     换成 Gemini Robotics-ER 2 的 Live 模型（经 Cloud Run 代理 er2-live-proxy，见 README 第 6 节）：
                       麦克风、相机、动作、搜索照旧。它只输出文字，所以回答再交给上面的 Gemini Live 原样念出来
                       （model_output/tts.py）：麦克风 ──► ER2 ──► 文字 ──► Gemini Live 念 ──► 扬声器

动作：启动时从 robot_view（python -m robot_view，另一个进程）读动作列表，作为函数声明交给 Gemini；
     Gemini 调用（如 look 转头）时经 HTTP 交给 robot_view 规划 / 审核 / 发送（model_output/actions/）。
     robot_view 没开就不挂动作工具，只能聊天。动作发给仿真还是真机由 robot_view 的 DEVICE 决定。

用法:  在 .env 里设置 DEVICE=mac 或 DEVICE=r1，（要动作的话先启动 robot_view）然后
       .venv/bin/python voice_chat.py
       说话即可。Ctrl-C 退出。

验证点:
  1. 能听懂中文/英文
  2. 用语音回答（不是文字；LIVE_MODEL=er2 时文字是 ER2 出的，语音是 Gemini Live 念的）
  3. 你插话时它会停下来听
  4. 多轮之间有记忆
  5. "往左看一下" → 调用 look，robot_view 审核页面出现计划
  6. "来玩猜东西的游戏" → 问三个是非题，然后调用 point_at 指出它猜的东西（GAME_PROMPT）
"""
from __future__ import annotations

import asyncio
import logging
import os

from dotenv import load_dotenv
from google.genai import types
from websockets.exceptions import InvalidStatus

load_dotenv(".env")
from er2_live_client import handshake_error  # noqa: E402
from gemini_client import ER2_MODEL, live_model, make_client, make_er2_client, model_name  # noqa: E402
from ingestion.audio import PcmSource, pump_pcm_to_gemini  # noqa: E402
from ingestion.audio.mac import MacMicSource  # noqa: E402
from ingestion.audio.r1.dds import R1AsrSource, pump_asr_text_to_gemini  # noqa: E402
from ingestion.audio.r1.pcm import R1MicSource  # noqa: E402
from ingestion.camera import CameraSource, pump_video_to_gemini  # noqa: E402
from ingestion.camera.mac import MacCameraSource  # noqa: E402
from ingestion.camera.r1 import R1CameraSource  # noqa: E402
from model_output import LiveTts, receive_from_gemini  # noqa: E402
from model_output.actions import handle_tool_call, load_robot_tools  # noqa: E402
from model_output.audio.mac import play_to_mac_speaker  # noqa: E402
from model_output.audio.r1 import play_to_r1_speaker  # noqa: E402
from dds_compat import warm_up_dds_types  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("voice")

OUT_RATE = 24000   # Gemini 返回语音的采样率

# ---- Live 模型（.env 里的 LIVE_MODEL）----
#   gemini : GEMINI_BACKEND / GEMINI_MODEL 指定的 Gemini Live，用语音回答
#   er2    : Gemini Robotics-ER 2 的 Live 模型，经 Cloud Run 代理 er2-live-proxy（凭据见 README 第 6 节）。麦克风、相机、
#            动作工具、Google 搜索照旧；它只输出文字，回答交给上面的 Gemini Live 原样念出来（所以 Gemini 后端也要能用）
LIVE_MODEL = live_model()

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
# 音频/视频推送循环与设备无关：ingestion/audio/pump.py、ingestion/camera/pump.py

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
VOICE = os.getenv("VOICE", "Puck")          # Puck/Charon/Kore/Fenrir/Aoede/Leda/Orus/Zephyr

SYSTEM_PROMPT = (
    "You are the voice of a Unitree R1 humanoid robot. "
    "Always reply in the same language the user just spoke in this turn; "
    "detect it from the user's speech, not from this instruction or any other context. "
    "If you are not sure which language it was, ask briefly in that language. "
    "Keep answers short — one or two sentences — because you are talking out loud. "
    "Use Google Search for weather, news, prices, or anything time-sensitive instead of saying you cannot check."
)
# 动作提示：robot_view 连上、挂了动作工具时用 MOTION_PROMPT，否则用 NO_MOTION_PROMPT
MOTION_PROMPT = (
    " You can move with the motion tools: look turns your head (positive yaw_deg = left, positive pitch_deg = down); "
    "point_at points your right arm at an object you can see in the camera image: give the object's center in the "
    "latest frame (x, y normalized 0-1000, x from left to right, y from top to bottom) and your best estimate of "
    "its distance from the camera. "
    "The head or arm returns to its resting pose by itself afterwards. "
    "Call a motion tool only when the user asks you to look, turn, or point at something; do not call it unprompted. "
    "Base what you say on the tool result: if its status is pending, the motion is waiting for a human to "
    "confirm it on the review page and you have not moved yet; if it returns an error, say briefly why you cannot."
)
NO_MOTION_PROMPT = " You cannot move right now; if asked to move, say that motion control is not connected."
# 小游戏"猜猜我选了哪个"：R1 问三个是非题，然后用 point_at 指出它猜的东西。只在挂了动作工具时加（要用 point_at）。
# 玩的时候建议在审核页面关掉"下发前人工审核"，否则猜完要等人点确认才会指；物体摆在正前方偏右、1～3 m（右手够得着）
GAME_PROMPT = (
    " Game \"Guess my object\": when the user says they want to play a guessing game, ask them to silently pick "
    "one object they can see in front of you and to say \"ready\". "
    "Then ask exactly three yes/no questions, one at a time, waiting for each answer "
    "(for example about its color, size, or what it is used for). Keep each question short. "
    "Only consider objects you can see in the latest camera frame that are in front of you or to your right, "
    "not on your far left, because your right arm cannot point there. "
    "After the third answer, say your guess out loud and call point_at on that object. "
    "Do not call point_at before the third answer. "
    "If point_at returns an error, just say your guess and briefly why you cannot point at it. "
    "After pointing, ask whether you guessed right."
)
# 小游戏\"猜猜我选了哪个\"：R1 问三个是非题，然后用 point_at 指出它猜的东西。只在挂了动作工具时加（要用 point_at）。
# 玩的时候建议在审核页面关掉\"下发前人工审核\"，否则猜完要等人点确认才会指；物体摆在正前方偏右、1～3 m（右手够得着）
GAME_PROMPT = (
    " Game \"Guess my object\": when the user says they want to play a guessing game, ask them to silently pick "
    "one object they can see in front of you and to say \"ready\". "
    "Then ask exactly three yes/no questions, one at a time, waiting for each answer "
    "(for example about its color, size, or what it is used for). Keep each question short. "
    "Only consider objects you can see in the latest camera frame that are in front of you or to your right, "
    "not on your far left, because your right arm cannot point there. "
    "After the third answer, say your guess out loud and call point_at on that object. "
    "Do not call point_at before the third answer. "
    "If point_at returns an error, just say your guess and briefly why you cannot point at it. "
    "After pointing, ask whether you guessed right."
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
        self.tts: LiveTts | None = None           # LIVE_MODEL=er2：把 ER2 的文字回答念出来
        self.last_frame: bytes | None = None      # 最后一帧发给模型的 JPEG（point_at 的标点调试图画在它上面）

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
    def _make_camera(self) -> CameraSource:
        if DEVICE == "r1":
            return R1CameraSource(ROBOT_IFACE)   # 截图频率见 ingestion/camera/r1/config.py
        return MacCameraSource()                 # 用哪个摄像头：.env 的 MAC_CAMERA_INDEX

    def _on_frame_sent(self, frame: bytes) -> None:
        self.last_frame = frame

    # ---------- 接收回调（注入给 model_output.receive_from_gemini）----------
    def _on_interrupted(self):
        """用户插话：立即解除半双工静音。（清空扬声器队列由接收器放 None 哨兵完成）"""
        self.speaking_until = 0.0
        self.audio_end = 0.0
        if self.tts:
            self.tts.cancel()

    def _on_user_speech(self):
        """
        LIVE_MODEL=er2：ER2 听到用户说话了。这时语音合成还在念上一句，就是用户插话——停下来听。
        （ER2 那边上一轮已经结束，不会报 interrupted，所以要自己判断；半双工下念的时候麦克风是静音的，走不到这里）
        """
        if self.tts and (self.tts.speaking or self._is_speaking()):
            log.info("⏹  你打断了它")
            self.tts.cancel()
            self._on_barge_in()

    # ---------- 主流程 ----------
    async def run(self):
        er2 = LIVE_MODEL == "er2"
        # er2 的 Client 要先跑一次 gcloud 取身份令牌（阻塞），放到线程里
        client = await asyncio.to_thread(make_er2_client) if er2 else make_client()
        from location import get_location
        loc = await asyncio.to_thread(get_location)
        # 动作工具：从 robot_view 读函数声明；没开 robot_view 时为空，只聊天
        robot_tools = await asyncio.to_thread(load_robot_tools)
        prompt = (SYSTEM_PROMPT + (MOTION_PROMPT + GAME_PROMPT if robot_tools else NO_MOTION_PROMPT)
                  + (" " + loc.prompt_text() if loc else "") + VISION_PROMPT)
        tools: list = [{"google_search": {}}]   # grounding：天气、新闻等实时信息走 Google 搜索
        if robot_tools:
            tools.append(types.Tool(function_declarations=robot_tools))
        config = types.LiveConnectConfig(
            response_modalities=["TEXT"] if er2 else ["AUDIO"],   # ER2 的 Live 模型只能输出文字，要 AUDIO 会被拒绝
            tools=tools,
            system_instruction=types.Content(parts=[types.Part(text=prompt)]),
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            # 不设 language_code：支持多语言，让模型按每轮用户说的语言自动选择回复语言
            speech_config=None if er2 else types.SpeechConfig(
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
            # 上下文压缩（滑动窗口）：不开的话，带视频的会话约 2 分钟就把上下文塞满，服务端直接断开
            # （APIError 1006 abnormal closure）；开了以后最早的内容被挤掉，会话能一直用下去。
            # 单条连接仍有约 10 分钟上限（服务端先发 GoAway），要更久得做会话恢复 + 重连。
            # ER2 代理还没验证过支不支持这一项，先只给 Gemini Live 开
            context_window_compression=None if er2 else types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow(),
            ),
        )
        model = ER2_MODEL if er2 else model_name()
        mic_desc = f"r1/{R1_MIC}" if DEVICE == "r1" else "mac"
        log.info("live=%s device=%s mic=%s voice=%s half_duplex=%s", LIVE_MODEL, DEVICE, mic_desc, VOICE, HALF_DUPLEX)
        if er2:
            # ER2 只输出文字 → 交给 Gemini Live（GEMINI_BACKEND / GEMINI_MODEL）原样念出来，音频进同一个扬声器队列
            self.tts = LiveTts(make_client(), model_name(), VOICE, self.spk_q)
            log.info("LIVE_MODEL=er2：这个模型只输出文字，回答由 %s 念出来", model_name())
        log.info("Connecting to %s ...", model)
        async with client.aio.live.connect(model=model, config=config) as session:
            tasks = [
                asyncio.create_task(receive_from_gemini(
                    session, self.spk_q,
                    on_interrupted=self._on_interrupted,
                    on_tool_call=(lambda tc: handle_tool_call(session, tc, latest_frame=lambda: self.last_frame))
                    if robot_tools else None,
                    speak=self.tts.speak if self.tts else None,
                    on_user_speech=self._on_user_speech if self.tts else None,
                )),
                asyncio.create_task(self.speaker_loop()),
            ]
            if self.tts:
                tasks.append(asyncio.create_task(self.tts.run()))
            cam = self._make_camera()
            if cam:
                cam.start()
                tasks.append(asyncio.create_task(
                    pump_video_to_gemini(cam, session, fps=VIDEO_FPS, dump_dir=VIDEO_DUMP_DIR or None,
                                         on_sent=self._on_frame_sent)
                ))
            if DEVICE == "r1" and R1_MIC == "dds":
                # 文字路径：固件 ASR → 整句发给 Gemini
                self.r1_asr = R1AsrSource(self.loop, ROBOT_IFACE, min_confidence=ASR_MIN_CONF)
                await asyncio.to_thread(self.r1_asr.start)
                tasks.append(asyncio.create_task(pump_asr_text_to_gemini(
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
                    pump_pcm_to_gemini(self.pcm_mic, session, is_muted=self._gemini_speaking)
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
    try:
        await VoiceChat().run()
    except InvalidStatus as e:
        if LIVE_MODEL != "er2":
            raise
        # 握手被拒：代理前面还有一层 Cloud Run 的身份校验，两层都可能拒，handshake_error 会说明是哪一层
        raise SystemExit(f"LIVE_MODEL=er2 连不上代理：{handshake_error(e.response)}") from None


def main():
    warm_up_dds_types()   # 必须在任何线程之前：规避 cyclonedds 0.10.2 多线程初始化消息类型的竞态（见 dds_compat.py）
    try:
        asyncio.run(_amain())
    except KeyboardInterrupt:
        print("\n👋 bye")


if __name__ == "__main__":
    main()
