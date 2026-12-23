""".venv/bin/python -m checks.check_summit_live：纯内存 Live 测试，不访问模型、设备或仿真。"""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, call, patch

from google.genai import types
from google.genai.errors import APIError

from robot_view.summit import live


MODEL = "gemini-live-test"
JPEG = b"\xff\xd8\xffframe\xff\xd9"
PCM = b"\xff\xd8\xff" + bytes(1277)  # 恰巧与 JPEG 魔数相同


def content(**kwargs):
    return types.LiveServerMessage(server_content=types.LiveServerContent(**kwargs))


class TestLive(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.incoming, self.outgoing, self.cloud = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
        self.ws = AsyncMock()
        self.ws.receive = self.incoming.get
        self.ws.send_json = self.ws.send_bytes = self.outgoing.put
        self.sim = AsyncMock()
        self.client = MagicMock()
        self.sdk = self.client.aio.__aenter__.return_value = MagicMock()
        self.connection = self.sdk.live.connect.return_value
        self.session = self.connection.__aenter__.return_value
        self.session.send_realtime_input = AsyncMock()
        self.session.send_client_content = AsyncMock()
        self.session.send_tool_response = AsyncMock()
        self.session.receive = MagicMock(side_effect=self.receive)
        factory = patch.object(live, "google_client", return_value=self.client)
        self.factory = factory.start()
        self.addCleanup(factory.stop)

    async def receive(self):
        while True:
            item = await self.cloud.get()
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item
            if item.server_content and item.server_content.turn_complete:
                return

    async def event(self):
        return await asyncio.wait_for(self.outgoing.get(), timeout=2)

    async def start(self):
        self.task = asyncio.create_task(live.live_chat(self.ws, self.sim, MODEL))
        self.addAsyncCleanup(self.disconnect)
        self.assertEqual(await self.event(), {"type": "ready"})

    async def disconnect(self):
        if not self.task.done():
            self.incoming.put_nowait({"type": "websocket.disconnect"})
        await asyncio.wait_for(self.task, timeout=2)
        self.ws.accept.assert_awaited_once()
        self.ws.close.assert_awaited_once()
        self.connection.__aexit__.assert_awaited_once()
        self.client.aio.__aexit__.assert_awaited_once()
        self.client.close.assert_called_once()

    def send(self, data):
        key = "text" if isinstance(data, str) else "bytes"
        self.incoming.put_nowait({"type": "websocket.receive", key: data})

    async def test_model_and_inputs(self):
        await self.start()
        params = self.sdk.live.connect.call_args.kwargs
        self.assertEqual(params["model"], MODEL)
        config = params["config"]
        self.assertEqual(config.response_modalities, ["AUDIO"])
        self.assertEqual({fn.name for fn in config.tools[0].function_declarations},
                         {"look", "point_right", "point_at", "nod", "wave"})
        self.send(b"A" + PCM)
        self.send(b"V" + JPEG)
        self.send(b"V")
        self.send("你好")
        await self.disconnect()
        audio, image = self.session.send_realtime_input.await_args_list
        self.assertEqual(audio.kwargs["audio"], types.Blob(data=PCM, mime_type="audio/pcm;rate=16000"))
        self.assertEqual(image.kwargs["video"], types.Blob(data=JPEG, mime_type="image/jpeg"))
        text = self.session.send_client_content.await_args.kwargs
        self.assertTrue(text["turn_complete"])
        self.assertEqual(text["turns"].parts[0].text, "你好")
        self.sim.execute.assert_not_awaited()

    async def test_multiturn_and_barge_in(self):
        await self.start()
        for message in [content(input_transcription=types.Transcription(text="请说")),
                        content(model_turn=types.Content(parts=[types.Part.from_bytes(data=PCM, mime_type="audio/pcm")])),
                        content(output_transcription=types.Transcription(text="你好")),
                        content(interrupted=True), content(turn_complete=True),
                        content(output_transcription=types.Transcription(text="再见"), turn_complete=True)]:
            self.cloud.put_nowait(message)
        self.assertEqual((await self.event())["role"], "user")
        self.assertEqual(await self.event(), PCM)
        self.assertEqual((await self.event())["text"], "你好")
        self.assertEqual((await self.event())["type"], "interrupted")
        self.assertEqual((await self.event())["type"], "turn_end")
        self.assertEqual((await self.event())["text"], "再见")
        self.assertEqual((await self.event())["type"], "turn_end")
        self.assertGreaterEqual(self.session.receive.call_count, 2)

    async def test_tools_return_submission_or_rejection(self):
        await self.start()
        motion = {"name": "wave", "duration_s": 7.1, "effective": {"count": 2}}
        self.sim.execute.side_effect = [motion, ValueError("private")]
        self.session.send_tool_response.side_effect = lambda **kwargs: self.cloud.put_nowait(content(turn_complete=True))
        self.cloud.put_nowait(types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[
            types.FunctionCall(name="wave", id="a"), types.FunctionCall(name="nod", id="b"),
            types.FunctionCall(name="jog_joint", id="c"),
            types.FunctionCall(name="look", args={"yaw_deg": False, "pitch_deg": 0}, id="d"),
            types.FunctionCall(name="point_at", args={"x": 500, "y": 400, "distance_m": 1.5}, id="e"),
        ])))
        event = await self.event()
        self.assertEqual(event["motion"], motion)
        self.assertIn("提交", event["text"])
        self.assertEqual((await self.event())["type"], "turn_end")
        self.assertEqual(self.sim.execute.await_args_list, [call("wave", {}), call("nod", {})])
        responses = self.session.send_tool_response.await_args.kwargs["function_responses"]
        self.assertEqual([r.id for r in responses], list("abcde"))
        self.assertEqual(responses[0].response, {"status": "submitted", "motion": motion})
        for response in responses[1:]:
            self.assertIn("error", response.response)
            self.assertNotIn("private", str(response.response))

    async def test_model_cancels_planning_and_queued_tool(self):
        await self.start()
        cancelled = asyncio.Event()

        async def planning(name, args):
            self.cloud.put_nowait(types.LiveServerMessage(tool_call_cancellation={"ids": ["a", "b"]}))
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        self.sim.execute.side_effect = planning
        self.cloud.put_nowait(types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[
            types.FunctionCall(name="wave", id="a"), types.FunctionCall(name="nod", id="b"),
        ])))
        await asyncio.wait_for(cancelled.wait(), timeout=2)
        await self.disconnect()
        self.sim.execute.assert_awaited_once_with("wave", {})
        self.session.send_tool_response.assert_not_awaited()
        self.assertTrue(self.outgoing.empty())

    async def test_point_at_needs_recent_frame_and_valid_coordinates(self):
        bridge = live._Bridge(self.ws, self.sim)
        self.sim.execute.return_value = {"name": "point_at", "duration_s": 8, "effective": {}}
        args = {"x": 600, "y": 400, "distance_m": 1.5}
        bridge.frame_at = live.monotonic() - 9
        self.assertIn("error", await bridge._action("point_at", args))
        bridge.frame_at = live.monotonic()
        self.assertIn("error", await bridge._action("point_at", {**args, "x": 1001}))
        self.assertEqual((await bridge._action("point_at", args))["status"], "submitted")
        self.sim.execute.assert_awaited_once_with("point_at", args)

    async def test_corrupt_packet_closes(self):
        await self.start()
        self.send(b"A" + bytes(1279))
        self.assertEqual((await self.event())["type"], "error")
        self.session.send_realtime_input.assert_not_awaited()

    async def test_model_error_redaction_no_fallback(self):
        await self.start()
        self.cloud.put_nowait(APIError(1008, "User location is not supported for the API use. private"))
        event = await self.event()
        self.assertEqual(event["type"], "error")
        self.assertIn("地区", event["text"])
        self.assertNotIn("private", str(event))
        self.factory.assert_called_once_with()
        self.sdk.live.connect.assert_called_once()

    async def test_handshake_error_never_signals_ready(self):
        self.connection.__aenter__.side_effect = APIError(403, "private")
        await asyncio.wait_for(live.live_chat(self.ws, self.sim, MODEL), timeout=2)
        event = await self.event()
        self.assertEqual(event["type"], "error")
        self.assertIn("权限", event["text"])
        self.assertIn("建立连接", event["text"])
        self.assertIn(MODEL, event["text"])
        self.assertIn("[HTTP 403]", event["text"])
        self.assertNotIn("private", event["text"])
        self.assertTrue(self.outgoing.empty())
        self.client.aio.__aexit__.assert_awaited_once()
        self.client.close.assert_called_once()
        self.ws.close.assert_awaited_once()

    async def test_disconnect_during_handshake(self):
        async def pending(*args):
            self.incoming.put_nowait({"type": "websocket.disconnect"})
            await asyncio.Future()

        self.connection.__aenter__.side_effect = pending
        await asyncio.wait_for(live.live_chat(self.ws, self.sim, MODEL), timeout=2)
        self.assertTrue(self.outgoing.empty())
        self.client.aio.__aexit__.assert_awaited_once()
        self.client.close.assert_called_once()
        self.ws.close.assert_awaited_once()

    async def test_empty_receive_does_not_spin(self):
        await self.start()
        self.cloud.put_nowait(None)
        await asyncio.wait_for(self.task, timeout=2)
        self.session.receive.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
