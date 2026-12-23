""".venv/bin/python -m checks.check_summit：离线测试，不调用云端，不开摄像头。"""
import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from google.genai import types
from google.genai.errors import APIError
from pydantic import ValidationError

from robot_view.summit import er2, planning, rps
from robot_view.summit.server import Hands, STATIC, model_error, model_request


def step(action, target="笔"):
    return {"action": action, "description": "展示动作", "target": target}


STEPS = [
    {**step("detect"), "point": [410, 269]}, step("pick"), step("detect", "本子"),
    step("place", "本子"), step("verify", "笔的位置"), step("stow", ""),
]
TASK = "把笔放到本子上"
ANSWER = "```json\n" + json.dumps({"steps": STEPS}, ensure_ascii=False) + "\n```"


class TestPlanning(unittest.IsolatedAsyncioTestCase):
    def test_no_credentials(self):
        with patch.dict(os.environ, ER2_PROXY_TOKEN="", GEMINI_API_KEY="your_key_here"):
            self.assertIsNone(er2.backend())

    def test_unavailable_target(self):
        plan = planning.Plan(steps=[], notice="画面中没有笔")
        self.assertFalse(plan.steps)
        self.assertEqual(plan.notice, "画面中没有笔")

    def test_invalid_plans(self):
        for steps in [[], [step("unknown")], [step("pick")], STEPS[:2], STEPS[:3] + [step("pick")],
                      [step("detect"), step("place")], [{**step("detect"), "point": [0, 1001]}]]:
            with self.subTest(steps=steps), self.assertRaises(ValidationError):
                planning.Plan(steps=steps)

    async def test_proxy_has_priority_and_carries_image(self):
        with patch.dict(os.environ, ER2_PROXY_TOKEN="stub", GEMINI_API_KEY="stub"), \
                patch.object(er2, "Er2LiveClient") as mock_client:
            client = mock_client.return_value.__aenter__.return_value
            client.ask = AsyncMock(return_value=ANSWER)
            plan = await planning.plan_task(TASK, b"image")
            self.assertIn(TASK, client.ask.await_args.args[0])
            self.assertEqual(client.ask.await_args.kwargs, {"image": b"image"})
            self.assertEqual(plan.steps[0].point, (410, 269))
            self.assertEqual(len(plan.steps), 6)
            client.ask.return_value = "not JSON"
            with self.assertRaises(er2.InvalidAnswer):
                await planning.plan_task(TASK, b"image")

    async def test_direct_live(self):
        async def receive():
            for part in [ANSWER[:10], ANSWER[10:]]:
                yield types.LiveServerMessage(server_content=types.LiveServerContent(
                    output_transcription=types.Transcription(text=part)))

        with patch.dict(os.environ, ER2_PROXY_TOKEN="", GEMINI_API_KEY="stub"), \
                patch.object(er2.genai, "Client") as sdk:
            client = MagicMock()
            sdk.return_value.aio.__aenter__.return_value = client
            session = client.live.connect.return_value.__aenter__.return_value
            session.send_client_content = AsyncMock()
            session.receive = receive
            plan = await planning.plan_task(TASK, b"image")
            self.assertEqual(plan.steps[3].action, "place")
            self.assertEqual(client.live.connect.call_args.kwargs["model"], er2.ER2_MODEL)
            parts = session.send_client_content.await_args.kwargs["turns"].parts
            self.assertEqual(parts[0].inline_data.data, b"image")
            self.assertIn(TASK, parts[1].text)

    def test_error_redaction(self):
        for code, reason, label in [(1008, "not found", "权限"), (1008, "API key not valid", "密钥"),
                                    (429, "busy", "配额"), (1011, "server", "暂时")]:
            message = model_error(APIError(code, f"{reason} private-data"))
            self.assertNotIn("private-data", message)
            self.assertIn(label, message)


class TestER2Game(unittest.IsolatedAsyncioTestCase):
    async def test_single_frame_and_all_counters(self):
        frame = b"one frozen frame"
        for human, robot, action in [("rock", "paper", "open_hand"), ("paper", "scissors", "v_sign"),
                                     ("scissors", "rock", "make_fist")]:
            with self.subTest(human=human), patch.dict(os.environ, ER2_PROXY_TOKEN="stub"), \
                    patch.object(er2, "Er2LiveClient") as mock_client:
                client = mock_client.return_value.__aenter__.return_value
                answer = {"human_gesture": human, "robot_gesture": robot, "action": action}
                client.ask = AsyncMock(return_value=json.dumps(answer))
                result = await rps.decide(frame)
                client.ask.assert_awaited_once_with(rps.PROMPT, image=frame)
                self.assertEqual(result.model_dump(), dict(answer, corrected=False))

    async def test_model_cannot_lose_or_draw(self):
        for robot in ("rock", "scissors", "paper", None):
            with self.subTest(robot=robot), patch.object(rps, "ask_json") as ask:
                ask.return_value = rps.Prediction(human_gesture="rock", robot_gesture=robot, action="make_fist")
                result = await rps.decide(b"frame")
                self.assertTrue(result.corrected)
                self.assertEqual((result.robot_gesture, result.action), ("paper", "open_hand"))

    async def test_unknown_has_no_action(self):
        with patch.object(rps, "ask_json") as ask:
            ask.return_value = rps.Prediction(human_gesture="unknown", robot_gesture="rock", action="make_fist")
            result = await rps.decide(b"frame")
            self.assertEqual(result.human_gesture, "unknown")
            self.assertIsNone(result.robot_gesture)
            self.assertIsNone(result.action)

    async def test_rejected_or_malformed_answer(self):
        with patch.dict(os.environ, ER2_PROXY_TOKEN="", GEMINI_API_KEY="stub"), patch.object(er2, "_direct") as direct:
            for answer in ["not json", '{"human_gesture":"other"}', '{"human_gesture":"rock","action":"other"}']:
                direct.return_value = answer
                with self.assertRaises(er2.InvalidAnswer):
                    await rps.decide(b"frame")
            direct.side_effect = APIError(1008, "User location is not supported for the API use. private")
            with self.assertRaises(HTTPException) as caught:
                async with model_request("无效的猜拳指令"):
                    await rps.decide(b"frame")
            self.assertIn("地区", caught.exception.detail)
            self.assertNotIn("private", caught.exception.detail)

    async def test_configuration_and_timeout(self):
        with patch.dict(os.environ, ER2_PROXY_TOKEN="", GEMINI_API_KEY=""):
            with self.assertRaises(HTTPException) as caught:
                async with model_request("无效的猜拳指令"):
                    self.fail("没有配置时不应发送图片")
            self.assertEqual(caught.exception.status_code, 503)
        with patch.dict(os.environ, ER2_PROXY_TOKEN="stub"):
            with self.assertRaises(HTTPException) as caught:
                async with model_request("无效的猜拳指令"):
                    raise asyncio.TimeoutError()
            self.assertEqual(caught.exception.status_code, 504)


class TestHands(unittest.TestCase):
    def test_local_recognizer(self):
        from ingestion.gesture.config import MODEL_PATH
        if not MODEL_PATH.exists():
            self.skipTest("未缓存手部模型，离线检查不下载")
        hands = Hands()
        self.addCleanup(hands.close)
        self.assertEqual(hands.read((STATIC / "art/desk.jpg").read_bytes()), {"gesture": None, "landmarks": []})


if __name__ == "__main__":
    unittest.main(verbosity=2)
