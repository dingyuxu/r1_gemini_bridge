"""The conversation must produce bounded virtual actions, not executable model text."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from google.genai import types
from google.genai.errors import APIError

from checks.check_summit_streams import sdk_session, content
from robot_view.summit import desk_game, desk_tasks, live, models


class GoAwayTest(unittest.IsolatedAsyncioTestCase):
    async def run_stream(self, *messages):
        client, _, session = sdk_session()
        ws = AsyncMock()
        ws.receive.side_effect = asyncio.Queue().get
        packets = iter(messages)

        async def receive():
            for packet in packets:
                if isinstance(packet, BaseException):
                    raise packet
                yield packet
                if packet.server_content and packet.server_content.turn_complete:
                    return

        session.receive.side_effect = receive
        with patch.object(models, 'stream_client', return_value=client):
            await asyncio.wait_for(live.live_chat(ws, AsyncMock(), models.streams()['live38']), 3)
        client.close.assert_called_once()
        ws.close.assert_awaited_once()
        return [call.args[0] for call in ws.send_json.await_args_list]

    @staticmethod
    def go_away(time_left='30s'):
        return types.LiveServerMessage(go_away=types.LiveServerGoAway(time_left=time_left))

    async def test_go_away_preserves_last_turn_and_duration(self):
        with self.assertLogs(live.log, level='INFO') as log:
            events = await self.run_stream(
                self.go_away('29.5s'), self.go_away('15s'),
                content(turn_complete=True, interaction_status='REQUIRES_ACTION'),
                content(output_transcription=types.Transcription(text='最后一句话'), turn_complete=True),
                APIError(1011, 'CANCELLED: GoAway deadline exceeded private'))
        self.assertEqual([e['type'] for e in events], ['ready','go_away','transcript','turn_end'])
        self.assertEqual(events[1]['time_left'], '29.5s')
        self.assertEqual(events[2]['text'], '最后一句话')
        self.assertIn('29.5s', str(log.output))
        self.assertNotIn('private', str(log.output))

    async def test_go_away_idle_eof_or_cancel(self):
        class CancelledPublicError(Exception):
            pass
        for ending in [(), (EOFError(),), (APIError(1000,'OK'),), (APIError(1,{'status':'CANCELLED'}),),
                       (APIError(1011,{'status':'ABORTED','message':'GoAway deadline exceeded'}),),
                       (APIError(1011,'GoAway deadline exceeded'),), (CancelledPublicError('expired'),),
                       (asyncio.CancelledError(),)]:
            with self.subTest(ending=ending):
                events = await self.run_stream(self.go_away(None), *ending)
                self.assertEqual(events, [{'type':'ready'}, {'type':'go_away','time_left':None}])

    async def test_go_away_does_not_hide_unrelated_failures(self):
        for messages in [(APIError(1011,'CANCELLED'),), (self.go_away(), APIError(403,'private')),
                         (self.go_away(), APIError(429,'quota')), (self.go_away(), RuntimeError('unexpected'))]:
            with self.subTest(messages=messages), self.assertLogs(live.log, level='WARNING'):
                events = await self.run_stream(*messages)
                self.assertEqual(events[-1]['type'], 'error')
                self.assertNotIn('private', events[-1]['text'])


class DeskTaskTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ws = AsyncMock()
        self.sim = AsyncMock()
        self.bridge = live._Bridge(self.ws, self.sim, models.streams()['live38'])
        self.bridge.session = AsyncMock()

    async def command(self, words, **kwargs):
        self.bridge.activity_sent = False
        self.bridge.words = words
        return await self.bridge._action('plan_task', {'goal':words, 'steps':['模型的一段说明，不是动作指令'], **kwargs})

    async def receipt(self, number, status):
        packet = b'D' + json.dumps({'id':number, 'status':status}).encode()
        self.ws.receive.side_effect = [{'type':'websocket.receive', 'bytes':packet}, {'type':'websocket.disconnect'}]
        await self.bridge.from_browser()

    def test_desktop_programs(self):
        for key, entry in desk_game.ITEMS.items():
            for command, dest in [(f'把{entry[0]}放到地上。','floor'), (f'将{entry[0]}放回桌面','table'),
                                  (f'请拿起{entry[0]}','show')]:
                task = desk_tasks.parse(command)
                self.assertEqual(task, desk_tasks.Task(key,dest))
                self.assertFalse(task.program(1)['preview'])
        for phrase in ['不要把篮球放地上', '把现实中的篮球放到地上', '如果把篮球放到地上会怎么样',
                       '请先算一下价格', '我在拍照', '把篮球放到火星', '把球砸地上']:
            self.assertIsNone(desk_tasks.parse(phrase))

    async def test_pen_notebook_selects_verified_replay_even_without_model_fields(self):
        for words, item in [('把笔放到本子上。','pen'), ('把桌面的蓝色笔放置在黄色笔记本上。','pen'),
                            ('请帮我将这支蓝笔移到这个本子的封面上','pen'), ('把橡皮擦放在本子上','eraser')]:
            with self.subTest(words=words):
                self.bridge.frame_at = live.monotonic()  # An open camera must not disable the virtual desk.
                result = await self.command(words)
                self.assertEqual(result['status'],'submitted')
                plan = self.ws.send_json.await_args.args[0]['activity']
                self.assertEqual((plan['kind'],plan['item'],plan['destination']), ('plan',item,'book'))
                self.assertFalse(plan['preview'])
                self.assertEqual((await self.command('那你做一下吧。'))['status'],'running')
                await self.receipt(plan['id'],'completed')
                self.assertEqual((await self.command('那你做一下吧。'))['status'],'completed')
        self.sim.execute.assert_not_awaited()

    async def test_notebook_intent_beats_ambiguous_model_summary(self):
        self.bridge.words = '把笔放到本子上。'
        result = await self.bridge._action('plan_task', {'goal':'移动蓝笔的步骤','steps':['确认位置'],
                                                      'object_id':'pen','destination':'table'})
        self.assertEqual(result['status'],'submitted')
        self.assertEqual(self.ws.send_json.await_args.args[0]['activity']['destination'],'book')

    async def test_structured_stationery_call_and_failure_retry(self):
        result = await self.command('请把钢笔搁在笔记本封面上', object_id='pen', destination='book')
        self.assertEqual(result['status'], 'submitted')
        plan = self.ws.send_json.await_args.args[0]['activity']
        self.assertEqual((plan['item'], plan['destination']), ('pen','book'))
        await self.receipt(plan['id'], 'failed')
        self.assertEqual((await self.command('那你做一下吧。'))['status'], 'submitted')

    async def test_notebook_respects_preview_and_exclusions(self):
        self.assertEqual((await self.command('先规划把笔放到本子上，先别执行'))['status'],'preview')
        self.assertEqual((await self.command('那你做一下吧'))['status'],'submitted')
        await self.receipt(self.bridge.task_number,'completed')
        for text in ['不要把笔放到本子上','把镜头里的笔放到本子上','把篮球放到本子上']:
            response = await self.command(text)
            self.assertEqual(response['status'],'planned')
            self.assertNotIn('item',self.ws.send_json.await_args.args[0]['activity'])
        self.assertIsNone(desk_tasks.resolve('把杯子放到本子上','放杯子',None,'cup','book','execute'))

    async def test_original_basketball_followup_does_not_restart(self):
        result = await self.command('把篮球放到地上。')
        self.assertEqual(result['status'],'submitted')
        program = self.ws.send_json.await_args.args[0]['activity']
        self.assertEqual((program['kind'],program['item'],program['destination']), ('desk','ball','floor'))
        self.assertEqual([s['op'] for s in program['steps']], ['locate','grasp','lift','carry','lower','release','stow'])
        self.assertNotIn('模型的一段说明',str(program))
        self.assertEqual((await self.command('那你做一下吧。'))['status'],'running')
        await self.receipt(100,'completed')
        self.assertEqual(self.bridge.task_status,'running')
        await self.receipt(program['id'],'completed')
        self.assertEqual((await self.command('那你做一下吧。'))['status'],'completed')
        self.ws.send_json.assert_awaited_once()
        self.assertEqual((await self.command('把它放回桌上'))['status'],'submitted')
        self.assertEqual(self.ws.send_json.await_args.args[0]['activity']['destination'],'table')
        self.bridge.session.send_realtime_input.assert_not_awaited()
        self.sim.execute.assert_not_awaited()

    async def test_preview_then_execute_stop_and_retry(self):
        self.assertEqual((await self.command('先规划把篮球放到地上，先别执行'))['status'],'preview')
        self.assertTrue(self.ws.send_json.await_args.args[0]['activity']['preview'])
        self.assertEqual((await self.command('那你做一下吧。'))['status'],'submitted')
        program = self.ws.send_json.await_args.args[0]['activity']
        self.assertFalse(program['preview'])
        self.assertEqual((await self.command('停止执行'))['status'],'stopping')
        self.assertEqual(self.ws.send_json.await_args.args[0]['activity']['kind'],'desk_stop')
        await self.receipt(program['id'],'stopped')
        self.assertEqual((await self.command('再做一下吧。'))['status'],'submitted')

    async def test_model_fields_and_invalid_goals(self):
        result = await self.command('拿起橙色篮球给大家看', object_id='ball',destination='show',mode='execute')
        self.assertEqual(result['status'],'submitted')
        await self.receipt(1,'completed')
        self.assertIn('error',await self.command('搬篮球',object_id='../ball',destination='floor'))
        self.assertIn('error',await self.command('搬篮球',object_id='ball',destination='other'))
        self.assertIn('error',await self.command('搬篮球',object_id='ball',destination='table',position=[0,1,2]))
        self.assertEqual((await self.command('安排一个读书会'))['status'],'planned')
        self.assertEqual(self.ws.send_json.await_args.args[0]['activity']['kind'],'plan')
        self.assertIn('error',await self.command('做一下',mode='resume'))
        with self.assertRaises(live._BadInput):
            await self.receipt(1,'trigger_motion')

    async def test_no_tool_voice_fallback_only_on_user_input(self):
        client, _, session = sdk_session()
        async def receive():
            if session.receive.call_count > 1:
                return
            yield content(output_transcription=types.Transcription(text='把篮球放到地上。'), turn_complete=True)
            yield content(input_transcription=types.Transcription(text='把篮球放'))
            yield content(input_transcription=types.Transcription(text='到地上。'), turn_complete=True)
            yield content(turn_complete=True)
        session.receive.side_effect = receive
        self.ws.receive.side_effect = asyncio.Queue().get
        with patch.object(models,'stream_client',return_value=client):
            await asyncio.wait_for(live.live_chat(self.ws,self.sim,models.streams()['live38']),3)
        programs = [c.args[0]['activity'] for c in self.ws.send_json.await_args_list if c.args[0]['type']=='activity']
        self.assertEqual(len(programs),1)
        self.assertEqual(programs[0]['item'],'ball')
        self.sim.execute.assert_not_awaited()
