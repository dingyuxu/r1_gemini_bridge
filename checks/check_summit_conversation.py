"""展台三种对话玩法：纯内存测试，无云端、设备或真实仿真。"""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from google.genai import types
from pydantic import ValidationError

from robot_view.summit import dialogue, live, models


POINT = {"x": 620, "y": 400, "distance_m": 2}
PLAN = {"goal": "准备读书会", "steps": ["选书", "发邀请", "整理讨论提纲"]}
RESULT = "【猜拳结果】玩家出石头，R1 出布，R1 获胜。"


class SingleTurn(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.history = []

    async def turn(self, words, event=None, *, voice=False, picture=False, **fields):
        request = dialogue.Question(model="flash", history=self.history, picture="/9j/" if picture else "",
                                    text="" if voice else words, audio="UklGRg==" if voice else "")
        fields.setdefault("reply", "好的。")
        answer = dialogue.Reply(transcript=words, game_event=event, **fields)
        with patch.object(models, "generate", return_value=answer) as generate:
            result = await dialogue.converse(request)
        self.assertEqual(generate.await_args.kwargs["audio"], b"RIFF" if voice else None)
        self.assertEqual(generate.await_args.kwargs["jpeg"], b"\xff\xd8\xff" if picture else None)
        self.history = (self.history + [dict(user=words, assistant=result.reply, game=result.game)])[-6:]
        return result

    async def test_three_answers_then_point(self):
        motion = {"name": "point_at", "args": POINT}
        # 每轮都模拟模型试图提前指向，且自行伪造下一轮状态。
        for words, event, stage in [("来玩猜东西", "start", "ready"), ("嗯，选好啦", "ready", "q1"),
                                    ("没听清", "repeat", "q1"), ("没错", "yes", "q2"), ("并不是", "no", "q3")]:
            result = await self.turn(words, event, voice=True, picture=True, game="guess", motion=motion)
            self.assertEqual(result.game, stage)
            self.assertIsNone(result.motion)
        result = await self.turn("是的", "yes", picture=True, motion=motion, reply="我猜是蓝色杯子。我猜对了吗？")
        self.assertEqual(result.motion.args, POINT)
        self.assertEqual(result.game, "verdict")
        self.assertNotIn("game_event", result.model_dump())
        self.assertIsNone((await self.turn("这次猜错了", "no")).game)

    async def test_no_photo_left_target_resume_and_stop(self):
        self.history = [dict(user="是", assistant="它是蓝色吗？", game="q3")]
        silent = await self.turn("", voice=True, activity={"kind": "rps", "move": "start"})
        self.assertIsNone(silent.activity)
        self.assertEqual(silent.game, "q3")
        result = await self.turn("不是", "no", motion={"name": "point_at", "args": POINT})
        self.assertEqual(result.game, "guess")
        self.assertIn("摄像头", result.reply)
        self.assertIsNone(result.motion)
        left = await self.turn("继续", "resume", picture=True, motion={"name": "point_at", "args": {**POINT, "x": 150}})
        self.assertIsNone(left.motion)
        self.assertEqual(left.game, "guess")
        resumed = await self.turn("现在呢", "resume", picture=True, motion={"name": "point_at", "args": POINT})
        self.assertEqual(resumed.game, "verdict")
        await self.turn("再玩一次", "start")
        stopped = await self.turn("结束游戏", "stop", motion={"name": "wave"})
        self.assertIsNone(stopped.game)
        self.assertIsNone(stopped.motion)

    async def test_activities_cannot_execute_or_replay(self):
        for activity in [{"kind": "rps", "move": "scissors"}, {"kind": "plan", **PLAN}]:
            result = await self.turn("用户口述", voice=True, activity=activity, motion={"name": "nod"})
            self.assertEqual(result.activity.model_dump(), activity)
            self.assertIsNone(result.motion)
        feedback = await self.turn(RESULT, activity={"kind": "rps", "move": "rock"}, motion={"name": "wave"})
        self.assertIsNone(feedback.activity)
        self.assertIsNone(feedback.motion)

    def test_invalid_activity(self):
        for activity in [{"kind": "rps", "move": "wave"}, {"kind": "rps", "move": "rock", "robot": "rock"},
                         {"kind": "plan", **PLAN, "steps": [" "]}, {"kind": "plan", **PLAN, "steps": ["x"] * 25},
                         {"kind": "plan", **PLAN, "steps": [{"name": "wave"}]}]:
            with self.assertRaises(ValidationError):
                dialogue.Reply(reply="test", activity=activity)


class Live(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.ws = AsyncMock()
        self.sim = AsyncMock()
        self.sim.execute.return_value = {"name": "point_at"}
        self.browser, self.cloud, self.events = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
        self.responses, self.inputs = asyncio.Queue(), asyncio.Queue()
        self.ws.receive, self.ws.send_json = self.browser.get, self.events.put
        client = MagicMock()
        sdk = client.aio.__aenter__.return_value = MagicMock()
        session = sdk.live.connect.return_value.__aenter__.return_value

        async def receive():
            yield await self.cloud.get()

        session.receive = MagicMock(side_effect=receive)
        session.send_tool_response = AsyncMock(
            side_effect=lambda **kw: self.responses.put_nowait(kw["function_responses"]))
        session.send_client_content = session.send_realtime_input = AsyncMock(
            side_effect=lambda **kw: self.inputs.put_nowait(kw))
        factory = patch.object(live, "google_client", return_value=client)
        factory.start()
        self.addCleanup(factory.stop)
        self.task = asyncio.create_task(live.live_chat(self.ws, self.sim, "fake"))
        self.addAsyncCleanup(self.disconnect)
        self.assertEqual(await self.event(), {"type": "ready"})
        self.tools = sdk.live.connect.call_args.kwargs["config"].tools

    async def disconnect(self):
        self.browser.put_nowait({"type": "websocket.disconnect"})
        await asyncio.wait_for(self.task, 2)

    async def event(self):
        return await asyncio.wait_for(self.events.get(), 2)

    async def call(self, *calls):
        functions = [types.FunctionCall(name=name, args=args, id=str(i)) for i, (name, args) in enumerate(calls)]
        self.cloud.put_nowait(types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=functions)))
        responses = await asyncio.wait_for(self.responses.get(), 2)
        return [r.response for r in responses]

    async def end_turn(self):
        self.cloud.put_nowait(types.LiveServerMessage(server_content=types.LiveServerContent(turn_complete=True)))
        self.assertEqual(await self.event(), {"type": "turn_end"})

    async def test_guess_cannot_skip_turns_and_requires_live_image(self):
        for event, expected in [("start", "ready"), ("ready", "q1"), ("yes", "q2"), ("no", "q3"), ("yes", "guess")]:
            result, duplicate, point = await self.call(
                ("guess_game", {"event": event}), ("guess_game", {"event": "yes"}), ("point_at", POINT))
            self.assertEqual(result["stage"], expected)
            self.assertEqual(await self.event(), {"type": "game", "game": expected})
            self.assertIn("error", duplicate)
            self.assertIn("error", point)
            await self.end_turn()
        self.assertIn("摄像头", result["instruction"])
        self.browser.put_nowait({"type": "websocket.receive", "bytes": b"V\xff\xd8\xfftest\xff\xd9"})
        self.assertIn("video", await asyncio.wait_for(self.inputs.get(), 2))
        result, left = await self.call(("guess_game", {"event": "resume"}), ("point_at", {**POINT, "x": 32}))
        self.assertIn("右侧", left["error"])
        self.assertEqual(await self.event(), {"type": "game", "game": "guess"})
        await self.end_turn()
        result, point, duplicate = await self.call(
            ("guess_game", {"event": "resume"}), ("point_at", POINT), ("point_at", POINT))
        self.assertEqual(point["status"], "submitted")
        self.assertIn("error", duplicate)
        self.assertEqual(await self.event(), {"type": "game", "game": "guess"})
        self.assertEqual((await self.event())["type"], "motion")
        self.assertEqual(await self.event(), {"type": "game", "game": "verdict"})
        await self.end_turn()
        done, = await self.call(("guess_game", {"event": "yes"}))
        self.assertEqual(done["stage"], "end")
        self.assertEqual(await self.event(), {"type": "game", "game": None})
        self.sim.execute.assert_awaited_once_with("point_at", POINT)

    async def test_rejected_point_still_waits_for_verdict(self):
        self.browser.put_nowait({"type": "websocket.receive", "bytes": b"V\xff\xd8\xfftest\xff\xd9"})
        await asyncio.wait_for(self.inputs.get(), 2)
        self.sim.execute.side_effect = ValueError("private")
        for event in ("start", "ready", "no", "yes", "no"):
            result, = await self.call(("guess_game", {"event": event}))
            self.assertEqual(await self.event(), {"type": "game", "game": result["stage"]})
            if result["stage"] != "guess":
                await self.end_turn()
        failed, = await self.call(("point_at", POINT))
        self.assertIn("error", failed)
        self.assertNotIn("private", str(failed))
        self.assertIn("猜对", failed["instruction"])
        self.assertEqual(await self.event(), {"type": "game", "game": "verdict"})
        await self.end_turn()
        await self.call(("play_rps", {"move": "start"}))
        self.assertEqual(await self.event(), {"type": "game", "game": None})
        self.assertEqual((await self.event())["type"], "activity")

    async def test_rps_counter_result_feedback_and_planning(self):
        self.assertEqual({fn.name for fn in self.tools[1].function_declarations},
                         {"guess_game", "play_rps", "plan_task"})
        for move, counter in [("start", None), ("rock", "paper"), ("paper", "scissors"),
                              ("scissors", "rock"), ("stop", None)]:
            result, = await self.call(("play_rps", {"move": move}))
            self.assertEqual(result.get("robot_gesture"), counter)
            self.assertEqual(await self.event(), {"type": "activity", "activity": {"kind": "rps", "move": move}})
            await self.end_turn()
        self.browser.put_nowait({"type": "websocket.receive", "text": RESULT})
        self.assertIn("turns", await asyncio.wait_for(self.inputs.get(), 2))
        replay, = await self.call(("play_rps", {"move": "rock"}))
        self.assertIn("error", replay)
        await self.end_turn()
        self.browser.put_nowait({"type": "websocket.receive", "text": "帮我安排个读书会"})
        await asyncio.wait_for(self.inputs.get(), 2)
        bad, = await self.call(("plan_task", {**PLAN, "steps": []}))
        self.assertIn("error", bad)
        blocked, result = await self.call(("wave", {}), ("plan_task", PLAN))
        self.assertIn("error", blocked)
        self.assertEqual(result["status"], "planned")
        self.assertEqual(await self.event(), {"type": "activity", "activity": {"kind": "plan", **PLAN}})
        self.sim.execute.assert_not_awaited()


if __name__ == "__main__":
    unittest.main(verbosity=2)
