"""展台多模型测试，不访问远端、不接触用户设备或真实凭据。"""
import json
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from google.genai.errors import APIError
from pydantic import ValidationError

from robot_view.summit import dialogue, models, planning, rps
from robot_view.summit.er2 import InvalidAnswer


class TextAndImage(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, GEMINI_BACKEND="vertex", GOOGLE_CLOUD_PROJECT="unit-test",
                                      GOOGLE_CLOUD_LOCATION="test-zone", GEMINI_API_KEY="unused",
                                      SUMMIT_FLASH_MODEL="test-flash", SUMMIT_PRO_MODEL="test-pro")
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_live_error_categories_and_redaction(self):
        for code, reason, expected in [
            (403, 'PERMISSION_DENIED', '项目权限'),
            (404, 'NOT_FOUND', '模型 ID'),
            (1008, 'Publisher model was not found or is not accessible', '区域可用性'),
            (1008, 'Permission aiplatform.endpoints.predict denied', 'aiplatform.endpoints.predict'),
            (403, 'USER_PROJECT_DENIED quota project', '配额项目'),
            (403, 'SERVICE_DISABLED', '未启用'),
            (403, 'BILLING_DISABLED', '计费'),
            (401, 'UNAUTHENTICATED', '身份凭据'),
        ]:
            with self.subTest(code=code, reason=reason):
                message = models.public_error(APIError(code, reason + ' private-user@example.test'))
                self.assertIn(expected, message)
                self.assertIn(f"{'HTTP' if code < 1000 else 'WS'} {code}", message)
                self.assertNotIn('private-user', message)

    def test_selection(self):
        with patch("google.auth.default") as default, patch.object(models.genai, "Client") as sdk:
            credentials = MagicMock(valid=True)
            default.return_value = (credentials, "other")
            models.google_client()
            sdk.assert_called_once_with(vertexai=True, credentials=credentials, project="unit-test", location="test-zone")
            self.assertEqual(os.environ["GEMINI_API_KEY"], "unused")
            self.assertNotIn("unused", json.dumps(models.status()))
            self.assertNotIn("unit-test", json.dumps(models.status()))

    async def test_helium_routing(self):
        with patch.dict(os.environ, SUMMIT_HELIUM_MODEL=""), patch.object(models, "google_client") as sdk:
            self.assertEqual(models.status()["models"]["helium"], "gemini-helium")
            api = sdk.return_value.aio.__aenter__.return_value
            generate = api.models.generate_content = AsyncMock(side_effect=[
                MagicMock(text='{"reply":"你好"}'),
                MagicMock(text='{"steps":[], "notice":"没有找到笔"}'),
                MagicMock(text='{"human_gesture":"paper","robot_gesture":"rock","action":"make_fist"}'),
            ])
            turn = await dialogue.converse(dialogue.Question(model="helium", text="你好"))
            plan = await planning.plan_task("请找笔", b"desk", "helium")
            decision = await rps.decide(b"hand", "helium")
            self.assertEqual(turn.reply, "你好")
            self.assertEqual(plan.notice, "没有找到笔")
            self.assertEqual((decision.robot_gesture, decision.corrected), ("scissors", True))
            self.assertEqual([c.kwargs['model'] for c in generate.await_args_list], ["gemini-helium"] * 3)
            self.assertEqual(generate.await_args.kwargs["contents"].parts[0].inline_data.data, b"hand")

    async def test_image_plan(self):
        answer = {"steps": [{"action":"detect", "target":"笔", "description":"定位笔", "point":[402,320]}]}
        with patch.object(models, "google_client") as sdk, patch.object(planning, "ask_json") as not_er2:
            api = sdk.return_value.aio.__aenter__.return_value
            generate = api.models.generate_content = AsyncMock(return_value=MagicMock(text=json.dumps(answer)))
            plan = await planning.plan_task("定位笔", b"photo", "flash")
            self.assertEqual(plan.steps[0].point, (402, 320))
            self.assertEqual(generate.await_args.kwargs["model"], "test-flash")
            self.assertEqual(generate.await_args.kwargs["contents"].parts[0].inline_data.data, b"photo")
            not_er2.assert_not_called()

    async def test_voice_frame_motion(self):
        answer = {"transcript":"向左看", "reply":"我来向左看。", "motion":{"name":"look", "args":{"yaw_deg":35,"pitch_deg":0}}}
        with patch.object(models, "google_client") as sdk:
            api = sdk.return_value.aio.__aenter__.return_value
            generate = api.models.generate_content = AsyncMock(return_value=MagicMock(text=json.dumps(answer)))
            reply = await dialogue.converse(dialogue.Question(model="pro", audio="UklGRg==", picture="/9j/"))
            self.assertEqual(reply.motion.args["yaw_deg"], 35)
            self.assertEqual(generate.await_args.kwargs["model"], "test-pro")
            parts = generate.await_args.kwargs["contents"].parts
            self.assertEqual([part.inline_data.mime_type for part in parts[:2]], ["image/jpeg", "audio/wav"])
            answer["motion"]["name"] = "jog_joint"
            generate.return_value.text = json.dumps(answer)
            with self.assertRaises(InvalidAnswer):
                await dialogue.converse(dialogue.Question(model="flash", text="不执行调试指令"))

    async def test_no_image_no_pointing(self):
        request = dialogue.Question(model="flash", text="指一下那边的杯子")
        with patch.object(models, "generate") as generate:
            generate.return_value = dialogue.Reply(reply="指向杯子", motion=dialogue.Motion(name="point_at", args={"x":500,"y":500,"distance_m":2}))
            reply = await dialogue.converse(request)
            self.assertIsNone(reply.motion)
            self.assertIn("摄像头", reply.reply)

    def test_reject_unlisted_model_and_types(self):
        with self.assertRaises(ValidationError):
            dialogue.Question(model="other", text="hello")
        for arg in (True, "20", float("inf")):
            with self.assertRaises(ValidationError):
                dialogue.Motion(name="look", args={"yaw_deg":arg})


if __name__ == "__main__":
    unittest.main(verbosity=2)
