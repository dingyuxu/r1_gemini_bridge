"""离线覆盖三个 Live 模型的 Web 白名单、会话协议和单图返回，不读真实凭据。"""
import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
from google.genai import types
from google.genai.errors import APIError
from starlette.websockets import WebSocketDisconnect

from robot_view.summit import er2, live, models, planning, server, sim_api


VERTEX = dict(GEMINI_BACKEND="vertex", GOOGLE_CLOUD_PROJECT="private-project", GOOGLE_CLOUD_LOCATION="other-region")
KEY = dict(GEMINI_BACKEND="apikey", GEMINI_API_KEY="private-api-key")
IDS = {"live1": "gemini-live-1", "live38": "gemini-3.8-live", "er2": "gemini-robotics-er-2-streaming-preview"}
IMAGE = b"\xff\xd8\xffphoto\xff\xd9"
SCAN = {"objects": [{"label": "杯子", "kind": "cup", "box": [201, 120, 430, 301], "distance_m": 1.2}]}
PLAN = {"steps": [{"action": "detect", "target": "笔", "description": "找到笔", "point": [300, 210]}]}


def sdk_session():
    client = MagicMock()
    api = client.aio.__aenter__.return_value = MagicMock()
    session = api.live.connect.return_value.__aenter__.return_value
    session.setup_complete = types.LiveServerSetupComplete()
    session.send_client_content = AsyncMock()
    session.send_realtime_input = AsyncMock()
    session.send_tool_response = AsyncMock()
    session.receive = MagicMock()
    return client, api, session


def content(**fields):
    return types.LiveServerMessage(server_content=types.LiveServerContent(**fields))


def tool(name, args):
    call = types.FunctionCall(name=name, id="tool-id", args=args)
    return types.LiveServerMessage(tool_call=types.LiveServerToolCall(function_calls=[call]))


class Routing(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, VERTEX, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_catalog_has_only_public_stream_fields(self):
        with patch.object(models, "google_client") as client, TestClient(
                server.create_app(), base_url="http://localhost") as web:
            status = web.get("/api/status").json()
            client.assert_not_called()
        self.assertEqual(set(status), {"google", "browser_hand", "streams", "provider"})
        self.assertEqual({s["key"]: s["model"] for s in status["streams"]}, IDS)
        self.assertEqual([s["label"] for s in status["streams"]], ["Live 1", "3.8 Live", "ER Streaming"])
        self.assertEqual([s["enabled"] for s in status["streams"]], [False, True, True])
        self.assertEqual([s["location"] for s in status["streams"]], ["", "us-central1", "global"])
        self.assertTrue(status["streams"][0]["reason"])
        self.assertNotIn("private", json.dumps(status))

    def test_cloud_run_general_location_alone_must_not_offer_live1(self):
        for location in ('global','us-central1',''):
            with self.subTest(location=location), patch.dict(os.environ, GOOGLE_CLOUD_LOCATION=location), \
                    patch.object(sim_api.SimulationRoom, 'get') as get, \
                    patch.object(models, 'stream_client') as factory, TestClient(
                        server.create_app(), base_url='http://localhost') as web:
                one, primary, er = web.get('/api/status').json()['streams']
                self.assertFalse(one['enabled'])
                self.assertIn('未配置', one['reason'])
                self.assertEqual(one['location'], '')
                self.assertTrue(primary['enabled'] and er['enabled'])
                with self.assertRaises(WebSocketDisconnect):
                    with web.websocket_connect('ws://localhost:8011/ws/live?model=live1',
                                               headers={'origin':'http://localhost:8011'}):
                        self.fail('No Live 1 session without a dedicated route')
                for path in ('/api/plan', '/api/sim/scan'):
                    response = web.post(path, params={'model':'live1','task':'找笔'}, content=IMAGE,
                                        headers={'Content-Type':'image/jpeg'})
                    self.assertEqual(response.status_code, 503)
                get.assert_not_awaited()
                factory.assert_not_called()

    def test_cloud_run_location_allows_explicit_live1_selection_and_connect(self):
        client, api, session = sdk_session()
        async def receive():
            if session.receive.call_count == 1:
                yield content(output_transcription=types.Transcription(text='你好'), turn_complete=True)
        session.receive.side_effect = receive
        with patch.dict(os.environ, GOOGLE_CLOUD_LOCATION='global', SUMMIT_LIVE1_LOCATION='global'), \
                patch.object(models, 'google_client', return_value=client) as factory, \
                patch.object(sim_api.SimulationRoom, 'get'), TestClient(
                    server.create_app(), base_url='http://localhost') as web:
            status = web.get('/api/status').json()
            one = status['streams'][0]
            self.assertTrue(one['enabled'])
            self.assertEqual((one['provider'], one['model'], one['location']), ('vertex', IDS['live1'], 'global'))
            self.assertEqual([s['location'] for s in status['streams'][1:]], ['us-central1', 'global'])
            factory.assert_not_called()
            with web.websocket_connect('ws://localhost:8011/ws/live?model=live1',
                                       headers={'origin':'http://localhost:8011'}) as ws:
                self.assertEqual(ws.receive_json(), {'type':'ready', 'model':IDS['live1'], 'provider':'vertex'})
                self.assertEqual(ws.receive_json()['text'], '你好')
            factory.assert_called_once_with(location='global')
            self.assertEqual(api.live.connect.call_args.kwargs['model'], IDS['live1'])
            self.assertEqual(api.live.connect.call_args.kwargs['config'].response_modalities, ['AUDIO'])

    def test_live1_config_precedence_never_uses_an_unrelated_key(self):
        with patch.dict(os.environ, GOOGLE_CLOUD_LOCATION='global', GEMINI_API_KEY='ignored'):
            self.assertEqual(models.streams()['live1'].provider, 'vertex')
            with patch.dict(os.environ, SUMMIT_LIVE1_API_KEY='dedicated'):
                self.assertEqual(models.streams()['live1'].provider, 'apikey')
                self.assertEqual(models.streams()['live38'].provider, 'vertex')
                with patch.dict(os.environ, SUMMIT_LIVE1_LOCATION='us-central1'):
                    one = models.streams()['live1']
                    self.assertEqual((one.provider, one.location), ('vertex', 'us-central1'))
            with patch.dict(os.environ, GOOGLE_CLOUD_PROJECT=''):
                self.assertFalse(models.streams()['live1'].enabled)
            with patch.dict(os.environ, SUMMIT_LIVE1_LOCATION='bad-region'):
                self.assertFalse(models.streams()['live1'].enabled)

    def test_vertex_client_has_per_model_location(self):
        with patch.dict(os.environ, SUMMIT_LIVE1_LOCATION="us"), patch("google.auth.default") as default, \
                patch.object(models.genai, "Client") as sdk:
            default.return_value = MagicMock(valid=True), "ignored-project"
            for key, expected in [("live1", "us"), ("live38", "us-central1"), ("er2", "global")]:
                models.stream_client(models.streams()[key])
                kwargs = sdk.call_args.kwargs
                self.assertTrue(kwargs["vertexai"])
                self.assertEqual(kwargs["location"], expected)
                self.assertEqual(kwargs["project"], "private-project")
                self.assertEqual(os.environ["GOOGLE_CLOUD_LOCATION"], "other-region")

    def test_explicit_live1_key_and_rejected_location(self):
        with patch.dict(os.environ, SUMMIT_LIVE1_API_KEY="private-live1"), patch.object(models.genai, "Client") as sdk:
            one = models.streams()["live1"]
            self.assertEqual(one.provider, "apikey")
            self.assertNotIn("private", json.dumps(models.stream_status()))
            models.stream_client(one)
            sdk.assert_called_once_with(vertexai=False, api_key="private-live1")
            with patch.dict(os.environ, SUMMIT_LIVE1_LOCATION="not-approved"):
                invalid = models.streams()["live1"]
                self.assertFalse(invalid.enabled)
                with self.assertRaises(models.NotConfigured):
                    models.stream_client(invalid)
            self.assertEqual(sdk.call_count, 1)

    def test_developer_api_and_explicit_proxy_do_not_fall_back(self):
        with patch.dict(os.environ, KEY, clear=True), patch.object(models.genai, "Client") as sdk:
            for stream in models.streams().values():
                self.assertTrue(stream.enabled)
                self.assertEqual((stream.provider, stream.location), ("apikey", ""))
                models.stream_client(stream)
                sdk.assert_called_with(vertexai=False, api_key="private-api-key")
            with patch.dict(os.environ, ER2_PROXY_TOKEN="private-proxy"), \
                    patch.object(er2, "make_er2_client", side_effect=SystemExit("private-error")):
                er = models.streams()["er2"]
                self.assertEqual(er.provider, "proxy")
                with self.assertRaises(er2.Er2LiveAuthError) as err:
                    models.stream_client(er)
                self.assertNotIn("private", str(err.exception))
            self.assertEqual(sdk.call_count, 3)

    def test_reject_old_models_and_missing_credentials_before_simulation(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(sim_api.SimulationRoom, "get") as get, \
                patch.object(models, "stream_client") as connect, TestClient(
                    server.create_app(), base_url="http://localhost") as web:
            self.assertFalse(any(s["enabled"] for s in web.get("/api/status").json()["streams"]))
            for key in ("live1", "er2", "live38", "gemini-3.8-live", "helium", "pro", "flash"):
                with self.assertRaises(WebSocketDisconnect):
                    with web.websocket_connect(f"ws://localhost:8011/ws/live?model={key}", headers={"origin": "http://localhost:8011"}):
                        self.fail("禁止未配置模型建连")
                for url in ("/api/sim/scan", "/api/plan"):
                    response = web.post(url, params={"model": key, "task": "扫描"}, content=IMAGE,
                                        headers={"Content-Type": "image/jpeg"})
                    self.assertEqual(response.status_code, 503 if key in IDS else 422)
            for url in ("/api/sim/talk", "/api/rps/flash"):
                self.assertIn(web.post(url).status_code, (404, 405))
            get.assert_not_awaited()
            connect.assert_not_called()

    def test_web_routes_resolve_the_exact_selected_stream(self):
        async def connected(ws, simulation, stream):
            await ws.accept()
            await ws.send_json({"id": stream.model})
            await ws.close()

        with patch.dict(os.environ, KEY, clear=True), patch.object(sim_api.SimulationRoom, "get"), \
                patch.object(live, "live_chat", side_effect=connected), patch.object(models, "stream_image") as image, \
                TestClient(server.create_app(), base_url="http://localhost") as web:
            for key in IDS:
                with web.websocket_connect(f"ws://localhost:8011/ws/live?model={key}", headers={"origin": "http://localhost:8011"}) as ws:
                    self.assertEqual(ws.receive_json(), {"id": IDS[key]})
                for url, schema, value in [("/api/sim/scan", sim_api.Environment, SCAN),
                                           ("/api/plan", planning.Plan, PLAN)]:
                    image.return_value = schema.model_validate(value)
                    response = web.post(url, params={"model": key, "task": "找笔"}, content=IMAGE,
                                        headers={"Content-Type": "image/jpeg"})
                    self.assertEqual(response.status_code, 200, response.text)
                    stream, prompt, response_schema, photo = image.await_args.args
                    self.assertEqual((stream.model, response_schema, photo), (IDS[key], schema, IMAGE))


class Protocol(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, KEY, clear=True)
        env.start()
        self.addCleanup(env.stop)
        sdk = patch.object(models, "stream_client")
        self.factory = sdk.start()
        self.addCleanup(sdk.stop)
        settle = patch.object(models, "FRAME_SETTLE_S", 0)
        settle.start()
        self.addCleanup(settle.stop)

    async def test_audio_video_text_and_er_transcripts(self):
        for key, stream in models.streams().items():
            client, api, session = sdk_session()
            self.factory.return_value = client
            ws = AsyncMock()
            ws.receive.side_effect = [{"type": "websocket.receive", "bytes": b"A" + bytes(1280)},
                                      {"type": "websocket.receive", "bytes": b"V" + IMAGE},
                                      {"type": "websocket.receive", "text": "你好"}, {"type": "websocket.disconnect"}]
            bridge = live._Bridge(ws, AsyncMock(), stream)
            bridge.session = session
            await bridge.from_browser()
            audio, video, text = session.send_realtime_input.await_args_list
            self.assertEqual(audio.kwargs["audio"].mime_type, "audio/pcm;rate=16000")
            self.assertEqual(video.kwargs["video"].data, IMAGE)
            self.assertEqual(text.kwargs, {"text": "你好"})
            session.send_client_content.assert_not_awaited()

            async def receive():
                if session.receive.call_count > 1:
                    return
                parts = [types.Part(text="hidden", thought=True), types.Part(text="你好"),
                         types.Part.from_bytes(data=b"pcm0", mime_type="audio/pcm")]
                yield content(model_turn=types.Content(parts=parts), input_transcription=types.Transcription(text="Hi"))
                yield content(output_transcription=types.Transcription(text="你好"), turn_complete=True)
                yield content(output_transcription=types.Transcription(text="再次问好"), turn_complete=True)

            session.receive.side_effect = receive
            ws.receive.side_effect = asyncio.Queue().get
            await asyncio.wait_for(live.live_chat(ws, AsyncMock(), stream), 2)
            config = api.live.connect.call_args.kwargs["config"]
            self.assertEqual(api.live.connect.call_args.kwargs["model"], IDS[key])
            self.assertEqual(config.response_modalities, ["TEXT" if key == "er2" else "AUDIO"])
            names = {f.name for t in config.tools for f in (t.function_declarations or [])}
            self.assertTrue({"guess_game", "play_rps", "plan_task", "point_at", "get_local_context"}.issubset(names))
            self.assertEqual(sum(t.google_search is not None for t in config.tools), 1)
            events = [call.args[0] for call in ws.send_json.await_args_list]
            self.assertEqual([event["text"] for event in events if event["type"] == "transcript"],
                             ["Hi", "你好", "再次问好"])
            if key == "er2":
                self.assertIsNone(config.speech_config)
                self.assertIsNone(config.output_audio_transcription)
                ws.send_bytes.assert_not_awaited()
            else:
                ws.send_bytes.assert_awaited_once_with(b"pcm0")
            client.close.assert_called_once()

    async def test_live1_does_not_accept_unacknowledged_session(self):
        client, api, session = sdk_session()
        self.factory.return_value = client
        session.setup_complete = None
        ws = AsyncMock()
        ws.receive.side_effect = asyncio.Queue().get
        await asyncio.wait_for(live.live_chat(ws, AsyncMock(), models.streams()['live1']), 2)
        ws.send_json.assert_awaited_once()
        self.assertEqual(ws.send_json.await_args.args[0]['type'], 'error')
        self.assertIn('握手确认', ws.send_json.await_args.args[0]['text'])
        api.live.connect.assert_called_once()
        session.receive.assert_not_called()

    async def test_live1_only_forwards_native_audio_from_the_requested_model(self):
        client, api, session = sdk_session()
        self.factory.return_value = client
        async def receive():
            if session.receive.call_count == 1:
                yield content(model_turn=types.Content(parts=[
                    types.Part.from_bytes(data=b'jpeg', mime_type='image/jpeg'),
                    types.Part.from_bytes(data=b'odd', mime_type='audio/pcm'),
                    types.Part.from_bytes(data=b'16kh', mime_type='audio/pcm;rate=16000'),
                    types.Part.from_bytes(data=b'good', mime_type='audio/pcm;rate=24000'),
                ]), turn_complete=True)
        session.receive.side_effect = receive
        ws = AsyncMock()
        ws.receive.side_effect = asyncio.Queue().get
        await asyncio.wait_for(live.live_chat(ws, AsyncMock(), models.streams()['live1']), 2)
        self.assertEqual(api.live.connect.call_args.kwargs['model'], 'gemini-live-1')
        self.assertEqual(ws.send_json.await_args_list[0].args[0],
                         {'type':'ready', 'model':'gemini-live-1', 'provider':'apikey'})
        ws.send_bytes.assert_awaited_once_with(b'good')

    async def test_live1_denial_does_not_fallback_or_disclose_error_details(self):
        for code in (403, 404, 1008):
            with self.subTest(code=code), patch.dict(os.environ, VERTEX, clear=True), \
                    patch.dict(os.environ, GOOGLE_CLOUD_LOCATION='global', SUMMIT_LIVE1_LOCATION='global'):
                self.factory.reset_mock()
                client, api, _ = sdk_session()
                self.factory.return_value = client
                api.live.connect.return_value.__aenter__.side_effect = APIError(
                    code, 'Publisher model not found: private' if code == 1008 else 'private')
                ws = AsyncMock()
                ws.receive.side_effect = asyncio.Queue().get
                stream = models.streams()['live1']
                await asyncio.wait_for(live.live_chat(ws, AsyncMock(), stream), 2)
                self.factory.assert_called_once_with(stream)
                api.live.connect.assert_called_once()
                event = ws.send_json.await_args.args[0]
                self.assertEqual(event['type'], 'error')
                self.assertIn('gemini-live-1 · global', event['text'])
                self.assertIn('gemini-live-1', event['text'])
                self.assertNotIn('3.8', event['text'])
                if code == 1008:
                    self.assertIn('[WS 1008] 当前 Vertex AI 项目在该端点找不到 Live 1', event['text'])
                self.assertNotIn('private', event['text'])

    async def test_live_image_requires_exact_tool_and_schema(self):
        for key, schema, payload in [("live1", sim_api.Environment, SCAN), ("live38", planning.Plan, PLAN)]:
            client, api, session = sdk_session()
            self.factory.return_value = client

            async def receive():
                yield tool("report_image", payload)

            session.receive.side_effect = receive
            result = await models.stream_image(models.streams()[key], "图中有什么？", schema, IMAGE)
            self.assertEqual(result, schema.model_validate(payload))
            args = api.live.connect.call_args.kwargs
            self.assertEqual(args["model"], IDS[key])
            fn, = args["config"].tools[0].function_declarations
            self.assertEqual(fn.name, "report_image")
            self.assertEqual(set(fn.parameters.properties), set(schema.model_fields))
            video, text = session.send_realtime_input.await_args_list
            self.assertEqual(video.kwargs["video"].data, IMAGE)
            self.assertEqual(text.kwargs["text"], "图中有什么？")
            self.assertEqual(session.send_tool_response.await_args.kwargs["function_responses"][0].id, "tool-id")
            api.models.generate_content.assert_not_called()
            client.close.assert_called_once()

    async def test_reject_audio_only_wrong_tool_and_failed_handshake(self):
        for message in [tool("wave", {}), tool("report_image", {"objects": [{}]}), content(turn_complete=True)]:
            client, api, session = sdk_session()
            self.factory.return_value = client

            async def receive():
                yield message

            session.receive.side_effect = receive
            with self.assertRaises(er2.InvalidAnswer):
                await models.stream_image(models.streams()["live38"], "prompt", sim_api.Environment, IMAGE)
            session.send_tool_response.assert_not_awaited()
            client.close.assert_called_once()
        with patch.object(api.live.connect.return_value, "__aenter__", side_effect=APIError(403, "private")):
            with self.assertRaises(APIError):
                await models.stream_image(models.streams()["live38"], "prompt", sim_api.Environment, IMAGE)
        self.assertEqual(self.factory.call_count, 4)

    async def test_er_image_is_text_only_and_does_not_change_models(self):
        client, api, session = sdk_session()
        self.factory.return_value = client

        async def receive():
            yield content(model_turn=types.Content(parts=[types.Part(text=json.dumps(PLAN))]), turn_complete=True)

        session.receive.side_effect = receive
        result = await models.stream_image(models.streams()["er2"], "找笔", planning.Plan, IMAGE)
        self.assertEqual(result, planning.Plan.model_validate(PLAN))
        self.assertEqual(api.live.connect.call_args.kwargs,
                         {"model": IDS["er2"], "config": {"response_modalities": ["TEXT"]}})
        parts = session.send_client_content.await_args.kwargs["turns"].parts
        self.assertEqual((parts[0].inline_data.data, parts[1].text), (IMAGE, "找笔"))
        api.models.generate_content.assert_not_called()
        client.close.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
