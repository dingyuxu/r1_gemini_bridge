"""检查 ER2 文字回答的语音播报：model_output/tts.py 的 LiveTts、receive_from_gemini 把回答文字交给它的那一段、
voice_chat 里的插话处理。

离线：Gemini Live 换成假的，按脚本回消息（正常 / 音频截短 / 不出声 / 念的不是原文 / 念之前断线 / 念到一半断线 / 连不上），
不需要任何凭据，也不出声。验证的是这边的处理逻辑：
    新会话先热身（音频不进扬声器）/ Markdown 记号不念 / 截短或没声音时重念一次 / 断线后重连、没出声的那句重念 /
    插话时停下并丢掉排队的 / 排队太久的不念 / 会话念满句数或空闲够久就换新的 / 念的和原文不一样时打警告
真实的 Gemini Live 念得对不对不在这里测。
用法（在仓库根目录）:
    .venv/bin/python -m checks.check_tts
全部通过时最后一行是"✅ 全部通过"，退出码 0；否则对应那条打 ❌，退出码 1。
"""
import asyncio
import contextlib
import io
import logging
import sys
from types import SimpleNamespace

import model_output.tts as tts
from model_output import TURN_END, LiveTts, receive_from_gemini

failed = 0
A, B, C = "Two plus three is five.", "我看到你坐在我面前的椅子上。", "What would you like me to do next?"
OTHER = "I am fine, thank you."


def check(desc: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  {'✅' if ok else '❌'} {desc}" + (f"  —— {detail}" if detail else ""))


def mark(text: str) -> bytes:
    """每段文字的假音频用不同的字节填充，这样能看出扬声器队列里的音频是哪一句的。"""
    return bytes([sum(text.encode()) % 250 + 1])


def message(*, audio: bytes = b"", said: str = "", heard: str = "", interrupted: bool = False, turn_complete: bool = False):
    """一条假的服务端消息（只有接收循环和 LiveTts 会读的那些字段）。"""
    parts = [SimpleNamespace(inline_data=SimpleNamespace(data=audio), text=None)] if audio else None
    return SimpleNamespace(tool_call=None, tool_call_cancellation=None, server_content=SimpleNamespace(
        interrupted=interrupted, turn_complete=turn_complete, grounding_metadata=None,
        input_transcription=SimpleNamespace(text=heard) if heard else None,
        output_transcription=SimpleNamespace(text=said) if said else None,
        model_turn=SimpleNamespace(parts=parts) if parts else None))


def full_audio_len(text: str) -> int:
    return int((tts._min_duration_s(text) * 2 + 0.2) * tts.BYTES_PER_S) // 2 * 2


class FakeLive:
    """假的 Gemini 后端：client.aio.live.connect() 给出假会话。plan[文字] = 接下来每次念它时的表现，用完后都正常。"""

    def __init__(self) -> None:
        self.sessions: list[FakeSession] = []
        self.connect_failures = 0          # 接下来几次建连直接失败
        self.plan: dict[str, list[str]] = {}
        self.aio = SimpleNamespace(live=self)

    def connect(self, *, model, config):
        return _Connecting(self)


class _Connecting:
    def __init__(self, live: FakeLive) -> None:
        self.live, self.session = live, None

    async def __aenter__(self):
        if self.live.connect_failures > 0:
            self.live.connect_failures -= 1
            raise OSError("fake: connection refused")
        self.session = FakeSession(self.live)
        self.live.sessions.append(self.session)
        return self.session

    async def __aexit__(self, *exc) -> bool:
        self.session.closed = True
        return False


class FakeSession:
    def __init__(self, live: FakeLive) -> None:
        self.live, self.sent, self.closed = live, [], False

    async def send_client_content(self, *, turns, turn_complete) -> None:
        self.sent.append(turns.parts[0].text)

    async def receive(self):
        text = self.sent[-1]
        queue = self.live.plan.get(text, [])
        how = queue.pop(0) if queue else "normal"
        if how == "die":
            raise ConnectionError("fake: session dropped")
        size = {"short": int(tts._min_duration_s(text) * 0.4 * tts.BYTES_PER_S) // 2 * 2, "silent": 0}.get(how, full_audio_len(text))
        audio = mark(text) * size
        step = max(size // 4, 2)
        for i in range(0, size, step):
            yield message(audio=audio[i:i + step], said=(OTHER if how == "wrong" else text) if i == 0 else "")
            if how == "die_mid":
                raise ConnectionError("fake: session dropped mid-sentence")
            if how == "slow":
                await asyncio.sleep(0.05)
        if how == "silent":
            yield message(said=f"<speaker:Default>{text}</speaker:Default>")
        yield message(turn_complete=True)


class Logs(logging.Handler):
    """收 LiveTts 打的警告（"已就绪"这种提示不算）。"""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())

    def take(self) -> list[str]:
        lines, self.lines = self.lines, []
        return lines


async def start(live: FakeLive | None = None):
    live = live or FakeLive()
    spk_q: asyncio.Queue = asyncio.Queue()
    engine = LiveTts(live, "fake-live", "Puck", spk_q)
    return live, spk_q, engine, asyncio.create_task(engine.run())


async def played(spk_q: asyncio.Queue, wait: float = 0.5) -> tuple[list[tuple[bytes, int]], bool]:
    """收扬声器队列，直到 TURN_END 或 wait 秒没有新东西 →（按顺序：哪一句的音频、多少字节；有没有收到 TURN_END）。"""
    runs: list[list] = []
    while True:
        try:
            item = await asyncio.wait_for(spk_q.get(), wait)
        except asyncio.TimeoutError:
            return [(m, n) for m, n in runs], False
        if item is TURN_END:
            return [(m, n) for m, n in runs], True
        if runs and runs[-1][0] == item[:1]:
            runs[-1][1] += len(item)
        else:
            runs.append([item[:1], len(item)])


# ====================================================================== LiveTts
async def check_live_tts(logs: Logs) -> None:
    tts.RETRY_DELAY_S = (0.02, 0.05)
    assert len({mark(t) for t in (A, B, C, tts.WARMUP)}) == 4

    live, q, engine, task = await start()
    engine.speak("**Two plus three** is `five`.")
    heard = await played(q)
    check("新会话先念一句热身，它的音频不进扬声器；之后才念交过来的话：音频完整，后面跟着 TURN_END；Markdown 记号不念",
          live.sessions[0].sent == [tts.WARMUP, A] and heard == ([(mark(A), full_audio_len(A))], True) and not logs.take(),
          f"发给会话的：{live.sessions[0].sent}")

    live.plan[A] = ["short"]
    engine.speak(A)
    (runs, ended), lines = await played(q), logs.take()
    check("音频被截短（比按语速上限算的最短时长还短）：重念一次，并打一条警告",
          live.sessions[0].sent[-2:] == [A, A] and ended and len(runs) == 1 and runs[0][1] > full_audio_len(A)
          and len(lines) == 1 and "截短" in lines[0] and "重念一次" in lines[0], "；".join(lines))

    live.plan[B] = ["silent", "silent"]
    engine.speak(B)
    (runs, ended), lines = await played(q, 0.3), logs.take()
    engine.speak(C)
    after = await played(q)
    check("一句话没有合成出声音：重念一次；还是没有就放过它（两条警告），不影响下一句",
          runs == [] and not ended and live.sessions[0].sent.count(B) == 2 and len(lines) == 2 and "不再重念" in lines[1]
          and after == ([(mark(C), full_audio_len(C))], True) and len(live.sessions) == 1, "；".join(lines))

    live.plan[C] = ["wrong"]
    engine.speak(C)
    (_, ended), lines = await played(q), logs.take()
    check("念的（输出转写）和原文不一样：打一条警告", ended and len(lines) == 1 and "不一样" in lines[0], "；".join(lines))

    live.plan[A] = ["die"]
    engine.speak(A)
    heard, lines = await played(q), logs.take()
    check("还没出声会话就断了：重连（新会话照样先热身），这句话在新会话里重念",
          len(live.sessions) == 2 and live.sessions[0].closed and live.sessions[1].sent == [tts.WARMUP, A]
          and heard == ([(mark(A), full_audio_len(A))], True) and any("重连" in ln for ln in lines), "；".join(lines))

    live.plan[B] = ["die_mid"]
    engine.speak(B)
    (runs, ended), _ = await played(q), logs.take()
    await asyncio.sleep(0.2)
    engine.speak(C)
    after = await played(q)
    check("念到一半会话断了：这句到此为止（补一个 TURN_END），不重念；重连后下一句正常",
          ended and len(runs) == 1 and runs[0][0] == mark(B) and runs[0][1] < full_audio_len(B)
          and live.sessions[2].sent == [tts.WARMUP, C] and after == ([(mark(C), full_audio_len(C))], True))
    task.cancel()

    logs.take()
    live, q, engine, task = await start()
    live.plan[A] = ["slow"]
    engine.speak(A)
    engine.speak(B)
    first = await asyncio.wait_for(q.get(), 1.0)
    was_speaking = engine.speaking
    engine.cancel()
    rest, _ = await played(q, 0.4)
    engine.speak(C)
    after = await played(q)
    check("cancel()（用户插话）：正在念的这句不再往扬声器送，排队的那句不念，换一个新会话；之后交来的话正常念",
          was_speaking and first[:1] == mark(A) and rest == [] and not engine.speaking and live.sessions[0].closed
          and B not in live.sessions[0].sent and live.sessions[1].sent == [tts.WARMUP, C]
          and after == ([(mark(C), full_audio_len(C))], True))
    task.cancel()

    live = FakeLive()
    live.connect_failures, tts.STALE_AFTER_S = 4, 0.1
    live, q, engine, task = await start(live)
    engine.speak(A)
    nothing, lines = await played(q, 0.6), logs.take()
    tts.STALE_AFTER_S = 15.0
    engine.speak(B)
    after = await played(q)
    check("连不上：打警告、隔一会儿重试；等连上时排队太久的那句不念了，之后交来的话正常念",
          nothing == ([], False) and live.sessions[0].sent == [tts.WARMUP, B] and after == ([(mark(B), full_audio_len(B))], True)
          and sum("不可用" in ln for ln in lines) == 4 and any("排队太久" in ln for ln in lines), "；".join(lines[-2:]))
    task.cancel()

    tts.SESSION_MAX_TURNS = 2
    live, q, engine, task = await start()
    for text in (A, B, C):
        engine.speak(text)
        await played(q)
    check("一个会话念满 SESSION_MAX_TURNS 句就换新的",
          [s.sent for s in live.sessions[:2]] == [[tts.WARMUP, A, B], [tts.WARMUP, C]] and live.sessions[0].closed)
    task.cancel()
    tts.SESSION_MAX_TURNS, tts.SESSION_MAX_AGE_S = 30, 0.15
    live, q, engine, task = await start()
    await asyncio.sleep(0.5)
    renewed = len(live.sessions)
    engine.speak(A)
    after = await played(q)
    check("空闲时会话用满 SESSION_MAX_AGE_S 就换新的（每个都先热身），之后照常念",
          renewed >= 3 and all(s.sent[0] == tts.WARMUP for s in live.sessions) and after == ([(mark(A), full_audio_len(A))], True)
          and not logs.take(), f"0.5 s 里开了 {renewed} 个会话")
    task.cancel()
    tts.SESSION_MAX_AGE_S = 300.0


# ====================================================================== 接收循环把回答文字交给语音合成
class ScriptedSession:
    """假的 Live 会话：receive() 每调一次交出一轮消息，交完就一直等。"""

    def __init__(self, turns: list[list]) -> None:
        self.turns = list(turns)

    async def receive(self):
        if not self.turns:
            await asyncio.Event().wait()
        for m in self.turns.pop(0):
            yield m


async def run_receiver(turns: list[list], **callbacks) -> list:
    spk_q: asyncio.Queue = asyncio.Queue()
    with contextlib.redirect_stdout(io.StringIO()):
        task = asyncio.create_task(receive_from_gemini(ScriptedSession(turns), spk_q, **callbacks))
        await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    return [spk_q.get_nowait() for _ in range(spk_q.qsize())]


async def check_receiver() -> None:
    spoken: list[str] = []
    counts = {"interrupted": 0, "user_speech": 0}
    items = await run_receiver(
        [[message(heard="hello"), message(said="Two plus "), message(said="three is five."), message(turn_complete=True)],
         [message(said="This will be "), message(interrupted=True), message(said="Fresh answer."), message(turn_complete=True)],
         [message(turn_complete=True)]],
        speak=spoken.append,
        on_interrupted=lambda: counts.__setitem__("interrupted", counts["interrupted"] + 1),
        on_user_speech=lambda: counts.__setitem__("user_speech", counts["user_speech"] + 1))
    check("给了 speak：每轮结束把这一轮的回答文字拼起来交给它，这一轮的 TURN_END 不由接收循环放；被打断的半句不交；"
          "没有文字的一轮照旧放 TURN_END；听到用户说话时调 on_user_speech",
          spoken == ["Two plus three is five.", "Fresh answer."] and items == [None, TURN_END]
          and counts == {"interrupted": 1, "user_speech": 1}, f"交给 speak 的：{spoken}")
    items = await run_receiver([[message(audio=b"\x01\x02", said="hi"), message(turn_complete=True)]])
    check("没给 speak（Gemini Live 自己出音频）：和以前一样，音频块进队列，本轮结束放 TURN_END", items == [b"\x01\x02", TURN_END])


# ====================================================================== voice_chat 里的插话处理
async def check_voice_chat() -> None:
    import voice_chat

    voice_chat.log.disabled = True                      # 不让"你打断了它"的日志混进检查输出
    chat = voice_chat.VoiceChat()
    cancels: list[int] = []
    chat.tts = SimpleNamespace(speaking=False, cancel=lambda: cancels.append(1))
    chat._on_user_speech()
    idle_ok = not cancels and chat.spk_q.empty()
    chat.speaking_until = chat.loop.time() + 5          # 扬声器还在出声
    chat._on_user_speech()
    playing_ok = len(cancels) == 1 and chat.spk_q.get_nowait() is None and chat.speaking_until == 0.0
    chat.tts.speaking = True                            # 语音合成还在出这一句的音频
    chat._on_user_speech()
    generating_ok = len(cancels) == 2 and chat.spk_q.get_nowait() is None
    check("ER2 听到用户说话时：语音合成还在念（或扬声器还在出声）→ 取消语音合成、清空扬声器、解除静音；没在念 → 什么都不做",
          idle_ok and playing_ok and generating_ok)
    chat._on_interrupted()
    check("ER2 报告被打断（interrupted）时也取消语音合成", len(cancels) == 3)


def main() -> None:
    logs = Logs()
    lg = logging.getLogger("llm.tts")
    lg.addHandler(logs)
    lg.setLevel(logging.INFO)
    lg.propagate = False
    print("[1] LiveTts（假的 Gemini Live）")
    asyncio.run(check_live_tts(logs))
    print("\n[2] 接收循环把回答文字交给语音合成")
    asyncio.run(check_receiver())
    print("\n[3] voice_chat 里的插话处理")
    asyncio.run(check_voice_chat())
    print()
    if failed:
        print(f"❌ {failed} 条没过")
        sys.exit(1)
    print("✅ 全部通过")


if __name__ == "__main__":
    main()
