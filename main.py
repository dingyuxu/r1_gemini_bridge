"""
R1 <-> Gemini Robotics ER 2 Streaming 桥接主程序。

    麦克风 ──┐
    摄像头 ──┼─► Live API 会话 (gemini-robotics-er-2-streaming-preview)
    心跳   ──┘          │ tool_call
                        ▼
                  ToolExecutor ─► Unitree R1 (或 SIM)

运行:  python main.py
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import time

from dotenv import load_dotenv
from google.genai import types

from gemini_client import make_client, model_name

from robot import TOOL_DECLARATIONS, ToolExecutor, make_backend
from sensors import Camera, Microphone, mic_device_from_env

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")
log = logging.getLogger("bridge")

MODEL = model_name()
HEARTBEAT_SEC = 1.0  # 视频输入限速 1 fps

SYSTEM_PROMPT = """You are the controller of a Unitree R1 humanoid robot.
You receive the user's voice (Chinese or English), the robot's camera frames, and periodic [HEARTBEAT] messages.

Rules:
- Act ONLY through the provided tools. Never describe an action without calling the tool.
- Multi-step commands ("walk forward then wave") must be executed step by step in ONE go:
  call the first tool, wait for its result, then IMMEDIATELY call the next tool. Do not stop
  and do not wait for the user between steps. Only after the LAST step, confirm with `say`.
- Keep moves short (<= 2 s) and re-observe the camera before continuing.
- If the user says 停 / stop / 别动, call `stop` immediately.
- If you are unsure, or a person/obstacle is very close in front, call `stop` and use `say` to ask.
- On a [HEARTBEAT] with no active task, just call `ack`.
- Reply to the user with `say` in the same language they used, in one short sentence.
"""

HEARTBEAT_PROMPT = (
    "[HEARTBEAT] Latest camera frame attached. If no task is active, call `ack`. "
    "If a task is active: check progress; if the current step is still fine call `ack`; "
    "if the step is done, call the next tool; if the goal is achieved, `say` so and `ack`."
)


class Bridge:
    def __init__(self):
        self.loop = asyncio.get_event_loop()
        self.executor = ToolExecutor(make_backend())
        self.mic = Microphone(self.loop, mic_device_from_env())
        self.camera = Camera(os.getenv("CAMERA_SOURCE", "0"))
        self.turn_done = asyncio.Event()
        self.last_msg_ts = time.monotonic()
        self.watchdog_sec = float(os.getenv("WATCHDOG_SEC", "8"))
        self._stopping = False

    # ---------- 输入 ----------
    async def mic_loop(self, session):
        async for chunk in self.mic.chunks():
            await session.send_realtime_input(
                media=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
            )

    async def heartbeat_loop(self, session):
        await asyncio.sleep(2)  # 等会话稳定
        while True:
            t0 = time.monotonic()
            frame = self.camera.latest_jpeg()
            if frame:
                await session.send_realtime_input(video=types.Blob(data=frame, mime_type="image/jpeg"))
                await session.send_realtime_input(text=HEARTBEAT_PROMPT)
                try:
                    await asyncio.wait_for(self.turn_done.wait(), timeout=10)
                except asyncio.TimeoutError:
                    log.warning("heartbeat: model turn timeout")
                self.turn_done.clear()
            dt = time.monotonic() - t0
            await asyncio.sleep(max(0.0, HEARTBEAT_SEC - dt))

    # ---------- 输出 ----------
    async def receive_loop(self, session):
        # 注意: SDK 的 session.receive() 在每个 turn_complete 后会结束迭代，
        # 所以必须外层 while True 持续重新进入，否则只能收到第一轮。
        while True:
            async for msg in session.receive():
                self.last_msg_ts = time.monotonic()
                if msg.tool_call:
                    responses = []
                    for call in msg.tool_call.function_calls:
                        log.info("tool_call %s(%s)", call.name, dict(call.args or {}))
                        # 阻塞的 SDK 调用放到线程里，避免卡住事件循环
                        result = await asyncio.to_thread(self.executor.execute, call.name, dict(call.args or {}))
                        log.info("  -> %s", result)
                        responses.append(types.FunctionResponse(name=call.name, response=result, id=call.id))
                    await session.send_tool_response(function_responses=responses)
                elif msg.server_content:
                    sc = msg.server_content
                    if sc.model_turn and sc.model_turn.parts:
                        for p in sc.model_turn.parts:
                            if p.text:
                                print(p.text, end="", flush=True)
                    if sc.turn_complete:
                        print()
                        self.turn_done.set()

    # ---------- 安全 ----------
    async def watchdog_loop(self):
        while True:
            await asyncio.sleep(1)
            if time.monotonic() - self.last_msg_ts > self.watchdog_sec:
                log.warning("watchdog: %.0fs 无模型消息，执行急停", self.watchdog_sec)
                await asyncio.to_thread(self.executor.execute, "stop", {})
                self.last_msg_ts = time.monotonic()

    # ---------- 主流程 ----------
    async def run(self):
        client = make_client()
        config = types.LiveConnectConfig(
            response_modalities=["TEXT"],
            tools=TOOL_DECLARATIONS,
            system_instruction=types.Content(parts=[types.Part(text=SYSTEM_PROMPT)]),
        )

        self.mic.start()
        self.camera.start()

        log.info("Connecting to %s ...", MODEL)
        async with client.aio.live.connect(model=MODEL, config=config) as session:
            log.info("✅ 已连接。对着麦克风说话，例如：「向前走一点，然后挥挥手」")
            tasks = [
                asyncio.create_task(self.receive_loop(session), name="recv"),
                asyncio.create_task(self.mic_loop(session), name="mic"),
                asyncio.create_task(self.heartbeat_loop(session), name="hb"),
                asyncio.create_task(self.watchdog_loop(), name="wd"),
            ]
            try:
                await asyncio.gather(*tasks)
            finally:
                for t in tasks:
                    t.cancel()
                self.executor.execute("stop", {})
                self.mic.stop()
                self.camera.stop()


def main():
    bridge = Bridge()

    def _sigint(*_):
        log.info("Ctrl-C: 急停并退出")
        bridge.executor.execute("stop", {})
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _sigint)
    try:
        bridge.loop.run_until_complete(bridge.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
