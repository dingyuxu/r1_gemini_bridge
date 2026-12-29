"""Exercise the eight desktop answers, visible branding and camera compatibility offline."""
import itertools
import unittest
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from robot_view.summit import desk_game, dialogue, live, models, server, tabletop


class DisplayTest(unittest.TestCase):
    def test_demo_table_is_separate_from_replay_and_fits(self):
        with TestClient(server.create_app(), base_url='http://localhost') as client:
            layout = client.get('/api/sim/table').json()
        self.assertEqual(layout['sample'], tabletop.scene_layout())
        self.assertEqual({o['id'] for o in layout['sample']['objects']}, {'pen', 'book', 'eraser'})
        self.assertEqual(len(layout['objects']), 8)
        self.assertEqual(set(layout['poses']), set(desk_game.ANSWERS.values()))
        table = layout['table']
        bounds = []
        for obj in layout['objects']:
            x, y, z, w, _, _, q = layout['poses'][obj['id']]
            a, b, height = obj['size']
            self.assertAlmostEqual(z - height/2, table['pos'][2] + table['size'][2]/2)
            self.assertAlmostEqual(w*w + q*q, 1)
            self.assertEqual(obj['label'], desk_game.ITEMS[obj['id']][0])
            c, s = abs(w*w - q*q), abs(2*w*q)
            dx, dy = (a*c + b*s)/2, (a*s + b*c)/2
            self.assertLess(abs(x-table['pos'][0])+dx, table['size'][0]/2)
            self.assertLess(abs(y-table['pos'][1])+dy, table['size'][1]/2)
            for ox, oy, rx, ry in bounds:
                self.assertTrue(abs(x-ox) > dx+rx or abs(y-oy) > dy+ry, obj['id'])
            bounds.append((x,y,dx,dy))

    def test_no_hardware_branding_in_ui_or_assistant_identity(self):
        text = [live.PROMPT, dialogue.SYSTEM]
        for path in server.STATIC.iterdir():
            if path.suffix in ('.js', '.html', '.css'):
                text.append(path.read_text())
        self.assertIn('Google Gemini', '\n'.join(text))
        for item in text:
            self.assertNotRegex(item, r'(?i)unitree|宇树|\br1\b')


class DeskGameTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bridge = live._Bridge(AsyncMock(), AsyncMock(), models.streams()['live38'])

    async def turn(self, event, **kwargs):
        self.bridge.game_event = None  # new user turn
        result = await self.bridge._action('guess_game', {'event': event, **kwargs})
        return result, self.bridge.ws.send_json.await_args.args[0]

    async def test_each_answer_unique_and_only_after_three_questions(self):
        seen = set()
        for answers in itertools.product(('yes','no'), repeat=3):
            result, ui = await self.turn('start')
            self.assertEqual(result['source'], 'desk')
            self.assertEqual(ui['desk'], {'remaining': 8, 'target': None})
            path = ''
            for pos, event in enumerate(('ready', *answers[:2])):
                result, ui = await self.turn(event)
                self.assertEqual(ui['game'], f'q{pos+1}')
                self.assertIn(desk_game.QUESTIONS[path], result['instruction'])
                self.assertEqual(ui['desk'], {'remaining': 8 >> pos, 'target': None})
                self.assertIn('error', await self.bridge._action('guess_game', {'event':'yes'}))
                self.assertEqual((result, ui), await self.turn('repeat'))
                path += '1' if answers[pos] == 'yes' else '0'
            result, ui = await self.turn(answers[2])
            self.assertEqual(ui['game'], 'verdict')
            target = ui['desk']['target']
            self.assertEqual(ui['desk']['remaining'], 1)
            self.assertIn(desk_game.ITEMS[target][0], result['instruction'])
            self.assertIn('error', await self.bridge._action('point_at', {'x':620,'y':400,'distance_m':1}))
            self.assertEqual((result, ui), await self.turn('repeat'))
            seen.add(target)
            answer, ui = await self.turn('yes')
            self.assertEqual(ui, {'type':'game', 'game':None, 'pickup':target})
            self.assertIn(desk_game.ITEMS[target][0], answer['instruction'])
            self.assertIsNone(self.bridge.desk_path)
            self.assertNotIn('pickup', (await self.turn('yes'))[1])
        self.assertEqual(seen, set(desk_game.ITEMS))
        self.bridge.simulation.execute.assert_not_awaited()

    async def test_no_pickup_on_stop_wrong_or_forged_target(self):
        for end in ('no', 'stop'):
            for event in ('start','ready','no','no','yes','repeat'):
                _, ui = await self.turn(event)
                self.assertNotIn('pickup', ui)
            self.bridge.game_event = None
            self.assertIn('error', await self.bridge._action('guess_game', {'event':'yes','target':'cup'}))
            self.assertEqual((await self.turn(end))[1], {'type':'game', 'game':None})
        self.bridge.simulation.execute.assert_not_awaited()

    async def test_stop_restart_and_explicit_camera(self):
        await self.turn('start', source='desk')
        await self.turn('ready')
        await self.turn('no')
        self.assertEqual((await self.turn('start'))[1]['desk']['remaining'], 8)
        self.assertEqual((await self.turn('stop'))[0]['stage'], 'end')
        self.assertIsNone(self.bridge.desk_path)
        _, ui = await self.turn('start', source='camera')
        self.assertNotIn('desk', ui)
        for event in ('ready', 'yes', 'yes', 'no'):
            result, ui = await self.turn(event)
        self.assertEqual(result['stage'], 'guess')
        self.assertIn('摄像头', result['instruction'])
        self.bridge.game_event = None
        self.assertIn('error', await self.bridge._action('guess_game', {'event':'start', 'source':'other'}))
