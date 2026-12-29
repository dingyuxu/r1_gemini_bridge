"""Daily aggregates with no personal data or live cloud access."""
from concurrent.futures import ThreadPoolExecutor
from unittest import IsolatedAsyncioTestCase, TestCase, mock
from uuid import uuid4

from fastapi.testclient import TestClient

from robot_view.summit import live, models, scoreboard as sb, server


def play(player, move='rock', robot='scissors'):
    return sb.Round(id=uuid4(), player=player, move=move, robot=robot, source='camera')


class GameTools(IsolatedAsyncioTestCase):
    async def test_live_web_sessions_wait_for_real_results(self):
        for model in models.streams().values():
            ws = mock.AsyncMock()
            bridge = live._Bridge(ws, mock.AsyncMock(), model)
            bridge.words = '石头，剪刀，布！'
            response = await bridge._action('play_rps', {'move':'paper'})
            self.assertNotIn('robot_gesture', response)
            self.assertEqual(ws.send_json.await_args.args[0]['activity']['move'], 'start')
            bridge.activity_sent = False
            bridge.words = '我出石头'
            response = await bridge._action('play_rps', {'move':'rock'})
            self.assertNotIn('robot_gesture', response)
            self.assertEqual(response['move'], 'rock')
            self.assertIn('自动接下一局', response['instruction'])
            bridge.activity_sent = False
            bridge.words = '不玩了'
            response = await bridge._action('play_rps', {'move':'stop'})
            self.assertIn('已退出', response['instruction'])
            self.assertEqual(ws.send_json.await_args.args[0]['activity']['move'], 'stop')


class ScoreTests(TestCase):
    def test_shared_today_distinct_players_and_correction(self):
        day = ['2026-12-27']
        board = sb.Scoreboard(clock=lambda: day[0])
        a,b = uuid4(),uuid4()
        rows = [play(a),play(a,robot='rock'),play(b,robot='paper')]
        with ThreadPoolExecutor(max_workers=6) as threads:
            list(threads.map(board.update, rows*10))
        self.assertEqual(board.update(), dict(day=day[0],scope='instance',players=2,rounds=3,wins=1,losses=1,draws=1))
        corrected = rows[0].model_copy(update={'move':'paper','correction':True})
        board.update(corrected)
        self.assertEqual(board.update(rows[0])['losses'],2)
        self.assertEqual(board.update(corrected)['rounds'],3)
        day[0] = '2026-12-28'
        self.assertEqual(board.update()['players'],0)
        with self.assertRaises(sb.HTTPException):
            board.update(corrected)

    def test_shared_store_cas_retries_foreign_writes(self):
        store = sb.Scoreboard('example-score-test')
        http = store.http = mock.Mock()
        other = play(uuid4(),robot='paper')
        previous = {}
        sb.apply(previous, other)
        missing = mock.Mock(status_code=404)
        latest = mock.Mock(status_code=200, headers={'x-goog-generation':'17'})
        latest.json.return_value = previous
        http.get.side_effect = [missing, latest]
        http.post.side_effect = [mock.Mock(status_code=412), mock.Mock(status_code=200)]
        data = store.update(play(uuid4()))
        self.assertEqual((data['players'],data['rounds'],data['scope']),(2,2,'shared'))
        self.assertEqual([c.kwargs['params']['ifGenerationMatch'] for c in http.post.call_args_list],['0','17'])
        store.close()
        http.close.assert_called_once()

    @mock.patch.dict('os.environ',{'SUMMIT_STATS_BUCKET':''})
    def test_api_validates_moves_and_no_player_details_in_summary(self):
        with TestClient(server.create_app(),base_url='http://localhost') as web:
            row = play(uuid4()).model_dump(mode='json')
            self.assertEqual(web.get('/api/rps/today').json()['rounds'],0)
            for bad in ({'move':'unknown'},{'recording':'bogus'},{'wins':300},{'player':'host'},{'source':'invalid'}):
                self.assertEqual(web.post('/api/rps/round',json={**row,**bad}).status_code,422)
            self.assertEqual(web.post('/api/rps/round',json=row).json()['wins'],1)
            self.assertEqual(web.post('/api/rps/round',json=row).json()['rounds'],1)
            self.assertEqual(web.post('/api/rps/round',json={**row,'player':str(uuid4())}).status_code,409)
            res = web.get('/api/rps/today')
            self.assertNotIn(row['player'],res.text)
            self.assertNotIn(row['id'],res.text)
            self.assertEqual(res.headers['cache-control'],'no-store')

    @mock.patch.dict('os.environ',{'SUMMIT_STATS_BUCKET':'invalid/path'})
    def test_invalid_shared_config_never_shows_local_counts(self):
        with TestClient(server.create_app(),base_url='http://localhost') as web:
            self.assertEqual(web.get('/api/rps/today').status_code,503)

    def test_outcomes(self):
        for move,loser in sb.BEATS.items():
            self.assertEqual(sb.result(move,move),'draws')
            self.assertEqual(sb.result(move,loser),'wins')
            self.assertEqual(sb.result(loser,move),'losses')
