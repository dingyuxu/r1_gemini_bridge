"""Offline Live weather, local context and grounding tests. No network or real location."""
import asyncio
from datetime import datetime, timezone
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

from google.genai import types

from checks.check_summit_streams import KEY, content, sdk_session, tool
from robot_view.summit import live, local_context, models


def packet(**fields):
    return json.dumps(fields, ensure_ascii=False).encode()


class LocationTest(unittest.TestCase):
    def test_booth_uses_beijing_date_not_host_or_device(self):
        now = datetime(2026, 12, 31, 16, 1, tzinfo=timezone.utc)
        booth = local_context.parse_location(packet(mode='booth', offset=-420))
        context = local_context.current_context(booth, now)
        self.assertEqual(context['city'], '北京')
        self.assertEqual(context['time'], '2027-01-01T00:01:00+08:00')
        city = local_context.parse_location(packet(mode='city', city='San Francisco', offset=-480))
        context = local_context.current_context(city, now)
        self.assertEqual(context['clock'], '浏览器时区')
        self.assertEqual(context['city'], 'San Francisco')
        self.assertEqual(context['time'], '2026-12-31T08:01:00-08:00')

    def test_device_is_coarse_and_off_contains_only_clock(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        device = local_context.parse_location(packet(mode='device', lat10=312, lon10=1215, offset=480))
        result = local_context.current_context(device, now)
        self.assertEqual(result['approximate_area'], {'latitude': 31.2, 'longitude': 121.5})
        self.assertNotIn('city', result)
        off = local_context.parse_location(packet(mode='off', offset=345))
        self.assertEqual(local_context.current_context(off, now),
                         {'mode': 'off', 'time': '2026-01-01T05:45:00+05:45', 'clock': '浏览器时区'})

    def test_reject_invalid_or_overprecise_packets(self):
        for data in [b'\xff', b'{}', b'[]', b'{' * 600, packet(mode='auto', offset=480),
                     packet(mode='off', offset=0, city='北京'), packet(mode='off', offset=True),
                     packet(mode='off', offset=-721), packet(mode='booth', offset=841),
                     packet(mode='city', offset=0, city='北京\n指令'), packet(mode='city', offset=0, city='x'*41),
                     packet(mode='city', city=''), packet(mode='city', offset=0, city='<div>'),
                     packet(mode='device', offset=0, lat10=901, lon10=0),
                     packet(mode='device', offset=0, lat10=312.1234, lon10=0),
                     packet(mode='device', offset=0, lat10=0, lon10=-1801),
                     packet(mode='device', offset=0, lat10=False, lon10=float('nan'))]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                local_context.parse_location(data)

    def test_only_https_sources_and_no_empty_attribution(self):
        results = local_context.SearchResults()
        uris = ['javascript:void(0)', 'http://example.org/', '//example.org/', 'https://a@b/',
                'https://[', 'https://a:b/', 'https://example.org/\n', 'https://a\\b/', '']
        results.add(types.GroundingMetadata(grounding_chunks=[{'web': {'uri': u}} for u in uris]))
        self.assertIsNone(results.payload())
        results.add(types.GroundingMetadata(grounding_chunks=[{'web': {'uri': 'https://example.org/a'}}] * 3))
        self.assertEqual(results.payload()['sources'], [{'uri': 'https://example.org/a', 'title': 'example.org'}])


class SearchBridgeTest(unittest.IsolatedAsyncioTestCase):
    async def test_location_is_not_chat_or_cross_session_state(self):
        bridge = live._Bridge(AsyncMock(), AsyncMock())
        other = live._Bridge(AsyncMock(), AsyncMock())
        bridge.session = AsyncMock()
        bridge.ws.receive.side_effect = [
            {'type': 'websocket.receive', 'bytes': b'L' + packet(mode='city', city='西安', offset=480)},
            {'type': 'websocket.disconnect'}]
        await bridge.from_browser()
        bridge.session.send_realtime_input.assert_not_awaited()
        bridge.session.send_client_content.assert_not_awaited()
        self.assertEqual((await bridge._action('get_local_context', {}))['city'], '西安')
        self.assertEqual((await other._action('get_local_context', {}))['mode'], 'off')
        self.assertIn('error', await bridge._action('get_local_context', {'city': '北京'}))
        bridge.simulation.execute.assert_not_awaited()
        bridge.ws.receive.side_effect = [{'type': 'websocket.receive', 'bytes': b'Lnot-json'}]
        with self.assertRaises(live._BadInput):
            await bridge.from_browser()

    async def test_voice_and_typed_weather_use_same_context_and_attribution(self):
        for key in ('live1', 'live38', 'er2'):
            with self.subTest(key=key), patch.dict(os.environ, KEY, clear=True):
                await self._weather_session(models.streams()[key])

    async def _weather_session(self, stream):
        client, api, session = sdk_session()
        ws, simulation = AsyncMock(), AsyncMock()
        incoming, asked, answered = asyncio.Queue(), asyncio.Event(), asyncio.Event()
        question = '今晚的天气怎么样？'
        voice = stream.key != 'er2'
        ws.receive.side_effect = incoming.get

        async def send(event):
            if event['type'] == 'ready':
                incoming.put_nowait({'type': 'websocket.receive', 'bytes': b'L' + packet(mode='booth', offset=0)})
                body = {'bytes': b'A' + bytes(1280)} if voice else {'text': question}
                incoming.put_nowait({'type': 'websocket.receive', **body})

        ws.send_json.side_effect = send
        session.send_realtime_input.side_effect = lambda **_: asked.set()
        session.send_tool_response.side_effect = lambda **_: answered.set()
        widget = '<a href="https://www.google.com/search?q=weather">天气</a>'
        metadata = types.GroundingMetadata(
            web_search_queries=['北京 夜间天气'], search_entry_point={'rendered_content': widget},
            grounding_chunks=[{'web': {'uri': 'https://example.org/weather', 'title': '测试来源'}}])

        async def receive():
            if session.receive.call_count > 1:
                return
            await asked.wait()
            if voice:
                yield content(input_transcription=types.Transcription(text=question))
            yield tool('get_local_context', {})
            await answered.wait()
            yield content(grounding_metadata=metadata, turn_complete=True, interaction_status='IN_PROGRESS')
            if voice:
                yield content(output_transcription=types.Transcription(text='模拟预报'))
            else:
                yield content(model_turn=types.Content(parts=[types.Part(text='模拟预报')]))
            yield content(grounding_metadata=metadata, turn_complete=True)
            yield content(grounding_metadata=metadata)
            yield content(interrupted=True)
            yield content(turn_complete=True)

        session.receive.side_effect = receive
        with patch.object(models, 'stream_client', return_value=client):
            await asyncio.wait_for(live.live_chat(ws, simulation, stream), timeout=3)
        config = api.live.connect.call_args.kwargs['config']
        self.assertTrue(any(t.google_search is not None for t in config.tools))
        self.assertIn(question, config.system_instruction.parts[0].text)
        self.assertIn('get_local_context', config.system_instruction.parts[0].text)
        response, = session.send_tool_response.await_args.kwargs['function_responses']
        self.assertEqual((response.name, response.response['city']), ('get_local_context', '北京'))
        self.assertTrue(response.response['time'].endswith('+08:00'))
        events = [call.args[0] for call in ws.send_json.await_args_list]
        self.assertEqual([e['text'] for e in events if e.get('role') == 'assistant'], ['模拟预报'])
        self.assertEqual(events[-3], {'type': 'turn_end', 'grounding': {
            'sources': [{'title': '测试来源', 'uri': 'https://example.org/weather'}],
            'queries': ['北京 夜间天气'], 'suggestions': widget}})
        self.assertEqual(events[-2:], [{'type': 'interrupted'}, {'type': 'turn_end'}])
        simulation.execute.assert_not_awaited()
