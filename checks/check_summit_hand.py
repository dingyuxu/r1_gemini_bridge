"""DEVICE=mac .venv/bin/python -m checks.check_summit_hand：只运行离线 MuJoCo 和本地 ASGI 应用。"""
import gzip
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import mujoco
import numpy as np

from robot_view.model import load_r1
from robot_view.summit import prepare_vision, server, simulation
from robot_view.summit.server import create_app


class TestSummitHand(unittest.TestCase):
    def test_worker_assets_and_compressed_cache(self):
        with tempfile.TemporaryDirectory() as temp:
            static = Path(temp) / 'summit/static'
            (Path(temp) / 'static/vendor').mkdir(parents=True)
            base = static / prepare_vision.DIRECTORY
            base.mkdir(parents=True)
            with patch.object(server, 'STATIC', static), TestClient(create_app(), base_url='http://localhost') as c:
                self.assertFalse(c.get('/api/status').json()['browser_hand'])
            for name in prepare_vision.ASSETS:
                (base / name).write_bytes(b'sample')
                (base / (name + '.gz')).write_bytes(gzip.compress(b'sample'))
            with patch.object(server, 'STATIC', static), TestClient(create_app(), base_url='http://localhost') as c:
                self.assertTrue(c.get('/api/status').json()['browser_hand'])
                for name, mime in prepare_vision.ASSETS.items():
                    path = f'/{base.name}/{name}'
                    compressed = c.get(path, headers={'Accept-Encoding': 'gzip, br'})
                    self.assertEqual(compressed.content, b'sample')
                    self.assertTrue(compressed.headers['content-type'].startswith(mime))
                    self.assertEqual(compressed.headers['content-encoding'], 'gzip')
                    self.assertIn('private', compressed.headers['cache-control'])
                    plain = c.get(path, headers={'Accept-Encoding': 'identity'})
                    self.assertEqual(plain.content, compressed.content)
                    self.assertNotIn('content-encoding', plain.headers)
                self.assertEqual(c.get(f'/{base.name}/unknown').status_code, 404)

    def test_warmup_reuses_recognizer_and_never_processes_a_photo(self):
        with patch('ingestion.gesture.GestureRecognizer') as ctor:
            recognizer = ctor.return_value
            recognizer.recognize.return_value = None
            hands = server.Hands()
            hands.prepare()
            hands.prepare()
            recognizer.recognize.assert_not_called()
            self.assertIsNone(hands.read(b'frame')['gesture'])
            ctor.assert_called_once()
            recognizer.recognize.assert_called_once_with(b'frame')
            hands.close()
            recognizer.close.assert_called_once()

    def test_reject_invalid_vision_package(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            with self.assertRaises(ValueError):
                prepare_vision.install(b'bad', path / 'model', path)
            self.assertEqual(list(path.iterdir()), [])

    def test_raise_pump_reveal_and_return(self):
        # 轨迹只计算一次，不占用、启动或中止共享的实时仿真。
        with (
            TestClient(create_app(), base_url='http://localhost') as client,
            patch.object(simulation, 'SummitSimulation', side_effect=AssertionError('不应启动实时仿真')),
            patch.object(simulation, 'build_hand_motion', wraps=simulation.build_hand_motion) as build,
        ):
            response = client.get('/api/sim/hand')
            self.assertEqual(response.status_code, 200)
            self.assertIn('private', response.headers['Cache-Control'])
            self.assertEqual(response.content, client.get('/api/sim/hand').content)
            build.assert_called_once_with()
        data = response.json()
        frames, show, rest = data['frames'], data['show_s'], data['rest_s']
        self.assertGreaterEqual(rest - show, 2)  # 给手指留足展开和展示的时间
        self.assertEqual(frames[0]['t'], 0)
        self.assertTrue(np.all(np.diff([f['t'] for f in frames]) > 0))
        self.assertTrue(all('msg' not in f and 'head_yaw' in f['joints_deg'] for f in frames))

        model = load_r1().model
        wrist = model.body('right_wrist_roll_link').id
        times = np.array([f['t'] for f in frames])
        xyz = np.array([f['xpos'] for f in frames])[:, 3*wrist:3*wrist+3]
        self.assertLess(np.linalg.norm(np.diff(xyz, axis=0), axis=1).max(), 0.03)
        # 实测两次上下摇拳后，右腕再次举到肩部附近。
        shoulder = model.body('right_shoulder_pitch_link').id
        height = frames[0]['xpos'][3*shoulder+2]
        high = xyz[times < show+0.1, 2] > height
        self.assertEqual(np.count_nonzero(~high[:-1] & high[1:]), 3)
        held = (times > show+0.8) & (times < rest)
        self.assertGreater(np.count_nonzero(held), 25)
        self.assertGreater(xyz[held, 2].min(), height-0.03)
        for i in np.flatnonzero(held):
            rot = np.zeros(9)
            mujoco.mju_quat2Mat(rot, np.array(frames[i]['xquat'][4*wrist:4*wrist+4]))
            # Revo2 局部 +X 朝指尖、+Y 朝掌心。亮手时指尖向上，掌心朝前。
            self.assertGreater(rot.reshape(3, 3)[2, 0], 0.9)
            self.assertGreater(rot.reshape(3, 3)[0, 1], 0.9)
        self.assertEqual(frames[-1]['arm_w'], 0)
        for joint, angle in frames[0]['joints_deg'].items():
            self.assertAlmostEqual(frames[-1]['joints_deg'][joint], angle, delta=1, msg=joint)

    def test_reject_collision_before_playback(self):
        with (
            TestClient(create_app(), base_url='http://localhost') as client,
            patch.object(simulation.SelfCollisionChecker, 'check', return_value={'ok': False, 'violation': '碰撞'}),
            patch.object(simulation.Simulator, 'receive_arm_sdk') as receive,
        ):
            self.assertEqual(client.get('/api/sim/hand').status_code, 422)
            receive.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
