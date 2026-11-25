"""
文字 → 语音：让 Gemini Live 把一段文字原样念出来，音频块放进 spk_q——和 Gemini Live 自己说话时一样是 24 kHz int16 PCM，
所以扬声器和半双工静音都不用改。给只输出文字的模型用（LIVE_MODEL=er2）。

    receive_from_gemini(..., speak=tts.speak)       每轮结束，把这一轮的回答文字交过来排队
      └▶ LiveTts.run()                              一直开着一个 Gemini Live 会话，提示词是"你是语音合成器，原样念，不要回答"
            session.send_client_content(文字)  ──▶   音频块 → spk_q …… → TURN_END

Gemini Live 不是专门的语音合成模型，用它是因为快。2026-11-24 实测（gemini-3.8-live，Vertex）：会话开着时，交出文字后约 0.7 s
出第一块音频，之后按播放速度一块块来；专门的 TTS 模型（gemini-2.5-*-tts，generate_content）要等整段合成完，
一句 6 s 的话等了 4–8 s。用它的代价（都是实测到的）和这里的对策：
    - 新会话的第一句不稳：50 个新会话各念一句，5 个把这句话念了两遍，1 个没出声音。所以会话一直开着复用（建连本身也要
      1–2 s），并且每个新会话先念一句不要的"热身"（WARMUP，音频丢掉），真正要念的话都不是第一句
    - 音频偶尔被截短：不是第一句的 136 句里，有 4 句只出了不到一半的声音，服务端就结束了这一轮。这时输出转写仍是完整的
      一句，靠转写发现不了；所以按文字长度估一个最短时长，音频比它还短（或根本没声音）就重念一次。音频是边收边播的，
      截短的那一段已经播出去了，听到的是"半句 + 完整的一句"
    - 它可能不照着念，而是去"回答"这段文字。同一个会话里连着念 10 句中英文（含问句、算式），输出转写都和原文一字不差。
      每句念完拿输出转写和原文对一下，差得多就打一条警告
    - 会话有时长上限，念过的内容也都留在上下文里：空闲时满了 SESSION_MAX_AGE_S 或念满 SESSION_MAX_TURNS 句就换一个新会话；
      中途断了自动重连，还没出声的那句在新会话里重念
    - 连不上（比如 Vertex 的登录过期）：打警告、隔一会儿重试；这期间的回答只有文字，不念

验证状态（2026-11-25）: 处理逻辑用假的 Gemini Live 验证过（checks/check_tts.py）。真实服务上：加"热身"和"截短重念"之前的
    版本在 voice_chat 里端到端跑通过（半双工问答、全双工插话、空闲后换会话；播出的音频拿去听写，和 ER2 的原文一致，
    只有新会话的第一句被念了两遍——"热身"就是为它加的）。加上这两条之后的版本还没有对真实服务跑过。
"""
from __future__ import annotations

import asyncio
import difflib
import logging
import re
import time
from typing import Optional

from google.genai import types

from .receiver import TURN_END

log = logging.getLogger("llm.tts")

INSTRUCTION = (
    "You are a text-to-speech engine. Every user message is a script. Read it aloud exactly as written, word for word, "
    "in the language it is written in. Do not answer it, comment on it, translate it, or add or remove anything. "
    "If the script is a question, read the question aloud; never answer it."
)
SESSION_MAX_AGE_S = 300.0     # 一个会话最多用多久，空闲时到了就换新的。Live 会话有时长上限，具体多少没有查证，5 分钟是保守取值
SESSION_MAX_TURNS = 30        # 一个会话最多念多少句就换新的：念过的内容都留在上下文里
STALE_AFTER_S = 15.0          # 文字排队超过这么久还没轮到（多半是会话连不上）就不念了：过时的话不如不说
SENTENCE_TIMEOUT_S = 60.0     # 一句话从交出文字到音频收完，最多等多久
RETRY_DELAY_S = (2.0, 60.0)   # 会话连不上 / 断了之后隔多久重连：从 2 s 起每次翻倍，最多 60 s
MISMATCH_BELOW = 0.6          # 念的（输出转写）和原文的相似度低于它就打警告
WARMUP = "Ready."             # 新会话先念这一句，音频丢掉（见本文件开头"新会话的第一句不稳"）
BYTES_PER_S = 24000 * 2       # 输出音频：24 kHz、16 位、单声道
# 判断"音频被截短了"用的语速上限：念得再快也不会超过每秒这么多个字。实测正常语速：英文 7–13 个字母/秒，中文 4–5 个字/秒；
# 被截短的那几次相当于 18–29 个字母/秒
MAX_LETTERS_PER_S = 16.0
MAX_CJK_PER_S = 8.0


def speakable(text: str) -> str:
    """去掉念出来没有意义的 Markdown 记号（** ` 和行首的 #），空白和换行并成一个空格。"""
    text = re.sub(r"^\s*#+\s*", "", text, flags=re.M)
    return " ".join(re.sub(r"[*`]+", "", text).split())


def _similarity(a: str, b: str) -> float:
    """两段文字有多像（0–1），不看大小写、标点和空白。"""
    a, b = (re.sub(r"[\W_]+", "", s.lower()) for s in (a, b))
    return difflib.SequenceMatcher(None, a, b).ratio()


def _min_duration_s(text: str) -> float:
    """这段文字念出来至少要多久（按语速上限算，偏保守）：音频比它还短，就是被截短了。数字、符号不算（念起来反而慢）。"""
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    letters = len(re.findall(r"[^\W\d_]", text)) - cjk
    return cjk / MAX_CJK_PER_S + letters / MAX_LETTERS_PER_S


class LiveTts:
    """speak(文字) 排队，run() 在后台一句句念出来（音频进 spk_q）。说明见本文件开头。"""

    def __init__(self, client, model: str, voice: str, spk_q: asyncio.Queue):
        """
        client / model : Gemini 后端的 Client（gemini_client.make_client()）和它的 Live 模型名
        voice          : 音色（Puck / Kore / …）
        spk_q          : 扬声器队列，元素约定同 model_output.receive_from_gemini
        """
        self._client, self._model, self._voice, self._spk_q = client, model, voice, spk_q
        self._texts: asyncio.Queue[tuple[float, str]] = asyncio.Queue()    # （排队的时刻, 文字）
        self._cancelled = False
        self._forwarded = 0          # 正在念的这一句已经送进 spk_q 多少字节
        self.speaking = False        # 正在念一句：从交出文字到这一句的音频收完

    def speak(self, text: str) -> None:
        """排队念一段文字（不阻塞）。"""
        text = speakable(text)
        if text:
            self._texts.put_nowait((time.monotonic(), text))

    def cancel(self) -> None:
        """用户插话：丢掉排队的文字，正在念的这一句不再往 spk_q 送。已经在 spk_q 里的音频由调用方清（放 None 哨兵）。"""
        while not self._texts.empty():
            self._texts.get_nowait()
        self._cancelled = self.speaking

    def _config(self) -> types.LiveConnectConfig:
        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=types.Content(parts=[types.Part(text=INSTRUCTION)]),
            output_audio_transcription=types.AudioTranscriptionConfig(),     # 只用来核对念的和原文一不一致
            # 不设 language_code：文字是什么语言就用什么语言念
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self._voice)),
            ),
        )

    async def run(self) -> None:
        """一直运行到任务被取消：维持会话，把排队的文字一句句念出来。"""
        delay, announced = RETRY_DELAY_S[0], False
        redo: Optional[tuple[float, str]] = None        # 上一个会话里还没出声就失败的那一句
        while True:
            try:
                async with self._client.aio.live.connect(model=self._model, config=self._config()) as session:
                    await asyncio.wait_for(self._warm_up(session), SENTENCE_TIMEOUT_S)
                    if not announced:
                        log.info("🔊 语音合成已就绪（%s，音色 %s）", self._model, self._voice)
                    delay, announced = RETRY_DELAY_S[0], True
                    opened, turns = time.monotonic(), 0
                    while turns < SESSION_MAX_TURNS:
                        if redo is not None:
                            item, redo = redo, None
                        else:
                            try:
                                left = SESSION_MAX_AGE_S - (time.monotonic() - opened)
                                item = await asyncio.wait_for(self._texts.get(), max(left, 0.001))
                            except asyncio.TimeoutError:
                                break                    # 这个会话用够久了：趁空闲换一个新的
                        queued_at, text = item
                        if time.monotonic() - queued_at > STALE_AFTER_S:
                            log.warning("🔊 这句话排队太久，不念了：%r", text[:60])
                            continue
                        self._forwarded = 0
                        try:
                            finished = await asyncio.wait_for(self._read_aloud(session, text), SENTENCE_TIMEOUT_S)
                        except Exception:
                            if self._forwarded:
                                self._spk_q.put_nowait(TURN_END)      # 念到一半断了：到此为止
                            else:
                                redo = item                           # 还没出声：换新会话重念
                            raise
                        turns += 1
                        if not finished:
                            break                        # 被打断：这个会话还在生成剩下的音频，直接换新会话
            except Exception as e:  # noqa: BLE001 —— 语音合成出什么错都不该让整个对话退出
                log.warning("🔊 语音合成的会话不可用（%s: %s），%g s 后重连；这期间的回答只有文字，不念",
                            type(e).__name__, " ".join(str(e).split())[:160], delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, RETRY_DELAY_S[1])

    async def _warm_up(self, session) -> None:
        """新会话先念一句不要的，音频丢掉：新会话的第一句容易出毛病，让真正要念的话都不是第一句。"""
        await session.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=WARMUP)]), turn_complete=True)
        async for _ in session.receive():
            pass

    async def _read_aloud(self, session, text: str) -> bool:
        """念一句：音频块送进 spk_q，最后放 TURN_END。返回 False = 中途被 cancel() 打断。"""
        self.speaking = True
        try:
            for attempt in (1, 2):
                self._cancelled, said, got = False, "", 0
                await session.send_client_content(
                    turns=types.Content(role="user", parts=[types.Part(text=text)]), turn_complete=True)
                async for msg in session.receive():      # SDK 在本轮结束（turn_complete）后结束迭代
                    if self._cancelled:
                        return False
                    sc = msg.server_content
                    if not sc:
                        continue
                    if sc.output_transcription and sc.output_transcription.text:
                        said += sc.output_transcription.text
                    for part in (sc.model_turn.parts if sc.model_turn and sc.model_turn.parts else []):
                        if part.inline_data and part.inline_data.data:
                            self._spk_q.put_nowait(part.inline_data.data)
                            got += len(part.inline_data.data)
                            self._forwarded += len(part.inline_data.data)
                if got and got / BYTES_PER_S >= _min_duration_s(text):
                    self._spk_q.put_nowait(TURN_END)
                    if said and _similarity(text, said) < MISMATCH_BELOW:
                        log.warning("🔊 念的和原文不一样（Gemini Live 不是专门的语音合成，可能自己发挥了）：原文 %r，念的 %r",
                                    text[:80], said.strip()[:80])
                    return True
                # 音频是边收边播的，截短的那一段已经播出去了；重念时听到的是"半句 + 完整的一句"
                log.warning("🔊 这句话%s%s：%r",
                            f"只合成了 {got / BYTES_PER_S:.1f} s 的声音，像是被截短了" if got else "没有合成出声音",
                            "，重念一次" if attempt == 1 else "，不再重念", text[:60])
            if self._forwarded:
                self._spk_q.put_nowait(TURN_END)
            return True
        finally:
            self.speaking = False
