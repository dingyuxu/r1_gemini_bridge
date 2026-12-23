"""DEVICE=mac .venv/bin/python -m checks.check_summit_sim：离线，实测本地 MuJoCo 关节与手腕位置。"""
import asyncio
import json
import os
import sys
import threading
import unittest
from unittest.mock import patch


class TestSummitSimulation(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.before = set(sys.modules)
        from robot_view.summit.simulation import SummitSimulation

        cls.bridge = SummitSimulation()
        cls.bridge.start()
        cls.addClassCleanup(cls.bridge.stop)

    async def asyncSetUp(self):
        await asyncio.sleep(0.4)  # 等落地和运控接管后的余振消退
        self.rest = self.bridge.frame()
        self.assertEqual(self.rest["motion"], "")
        self.assertEqual(self.rest.keys(), self.bridge.sim.frame().keys() | {"motion", "joints_deg"})
        json.dumps(self.rest, allow_nan=False)

    async def asyncTearDown(self):
        self.bridge.abort()
        await asyncio.wait_for(self._observe(), timeout=2)
        for module in ("robot_view.twin", "unitree_sdk2py", "cyclonedds", "dds_compat", "cv2", "ingestion"):
            self.assertNotIn(module, sys.modules.keys() - self.before)

    async def _observe(self):
        frames = []
        while (frame := self.bridge.frame())["motion"]:
            frames.append(frame)
            await asyncio.sleep(0.035)
        return frames

    async def _motion(self, name, args, joint):
        info = await asyncio.wait_for(self.bridge.execute(name, args), timeout=5)
        json.dumps(info, allow_nan=False)
        self.assertEqual(info["name"], name)
        self.assertEqual(self.bridge.frame()["motion"], name)
        self.assertNotIn("frames", info)
        with self.assertRaisesRegex(ValueError, "正在执行"):
            await self.bridge.execute("nod", {})
        frames = await asyncio.wait_for(self._observe(), timeout=info["duration_s"] + 2)
        self.assertTrue(frames)
        self.assertTrue(all(f["motion"] == name for f in frames))
        self.assertTrue(any(0 < f["arm_w"] < 1 for f in frames))
        await asyncio.sleep(0.5)
        end = self.bridge.frame()
        self.assertEqual((end["motion"], end["arm_w"]), ("", 0))
        angles = [f["joints_deg"][joint] for f in frames]
        print(f"\n{name} {joint}：{min(angles):.1f}°～{max(angles):.1f}°，恢复至 {end['joints_deg'][joint]:.1f}°")
        for key, value in self.rest["joints_deg"].items():
            self.assertAlmostEqual(end["joints_deg"][key], value, delta=2, msg=key)
        return info["effective"], frames

    async def test_wave(self):
        _, frames = await self._motion("wave", {}, "right_shoulder_yaw")
        bodies = {b["name"]: 3 * b["id"] for b in self.bridge.scene["bodies"]}
        wrist, shoulder = bodies["right_wrist_roll_link"], bodies["right_shoulder_pitch_link"]
        raised = [f for f in frames if f["xpos"][wrist + 2] - f["xpos"][shoulder + 2] > 0.08]
        self.assertTrue(raised, "右腕没有抬到肩膀上方")
        lateral = [f["xpos"][wrist + 1] - f["xpos"][shoulder + 1] for f in raised]
        print(f"挥手：抬起后右腕横摆 {(max(lateral) - min(lateral))*100:.1f} cm")
        self.assertGreater(max(lateral) - min(lateral), 0.06)
        signs = []
        for frame in raised:
            yaw = frame["joints_deg"]["right_shoulder_yaw"]
            if abs(yaw) > 10 and (not signs or signs[-1] != (yaw > 0)):
                signs.append(yaw > 0)
        self.assertEqual(signs, [False, True, False, True, False])

    async def test_nod(self):
        _, frames = await self._motion("nod", {}, "head_pitch")
        self.assertGreater(max(f["joints_deg"]["head_pitch"] for f in frames), 13)

    async def test_look(self):
        _, frames = await self._motion("look", {"yaw_deg": 32, "pitch_deg": -12}, "head_yaw")
        self.assertTrue(any(f["joints_deg"]["head_yaw"] > 29 and f["joints_deg"]["head_pitch"] < -9 for f in frames))

    async def test_point_right(self):
        _, frames = await self._motion("point_right", {"azimuth_deg": -35, "elevation_deg": 10}, "right_shoulder_pitch")
        self.assertLess(min(f["joints_deg"]["right_shoulder_pitch"] for f in frames), -60)

    async def test_point_at(self):
        with patch.dict(os.environ, DEVICE="mac", MAC_CAMERA_HFOV="60", MAC_CAMERA_LENS="pinhole",
                        MAC_CAMERA_ASPECT="16:9", MAC_CAMERA_PITCH_DOWN="0"):
            effect, frames = await self._motion("point_at", {"x": 750, "y": 500, "distance_m": 2}, "right_shoulder_pitch")
        self.assertIn("Mac", effect["camera"])
        self.assertLess(effect["target_xyz_m"][1], -0.4)
        self.assertLess(min(f["joints_deg"]["right_shoulder_pitch"] for f in frames), -60)

    async def test_abort(self):
        await self.bridge.execute("look", {"yaw_deg": -55, "pitch_deg": 5})
        await asyncio.sleep(0.75)
        self.assertLess(self.bridge.frame()["joints_deg"]["head_yaw"], -10)
        self.assertTrue(self.bridge.abort())
        frames = await asyncio.wait_for(self._observe(), timeout=2)
        weights = [f["arm_w"] for f in frames]
        self.assertEqual(weights, sorted(weights, reverse=True))
        self.assertGreater(len(set(weights)), 10)
        self.assertGreater(min(f["joints_deg"]["head_yaw"] for f in frames), -40)
        await asyncio.sleep(0.4)
        self.assertAlmostEqual(self.bridge.frame()["joints_deg"]["head_yaw"], 0, delta=1)

    async def test_abort_during_planning(self):
        entered, resume = threading.Event(), threading.Event()
        check = self.bridge._checker.check

        def wait_here(*args):
            entered.set()
            self.assertTrue(resume.wait(3))
            return check(*args)

        before = self.bridge.sim.stand_in.arm_count
        with patch.object(self.bridge._checker, "check", wait_here):
            task = asyncio.create_task(self.bridge.execute("nod", {}))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                self.assertEqual(self.bridge.frame()["motion"], "")
                with self.assertRaisesRegex(ValueError, "正在执行"):
                    await self.bridge.execute("wave", {})
                self.assertTrue(self.bridge.abort())
            finally:
                resume.set()
            with self.assertRaisesRegex(ValueError, "中止"):
                await asyncio.wait_for(task, timeout=2)
        self.assertEqual(self.bridge.sim.stand_in.arm_count, before)

    async def test_stop_while_moving(self):
        await self.bridge.execute("look", {"yaw_deg": 25, "pitch_deg": 10})
        await asyncio.sleep(0.3)
        self.assertEqual(self.bridge.frame()["arm_w"], 1)
        try:
            await asyncio.wait_for(asyncio.to_thread(self.bridge.stop), timeout=3)
            frame = self.bridge.frame()
            self.assertEqual((frame["motion"], frame["arm_w"]), ("", 0))
            with self.assertRaisesRegex(ValueError, "尚未启动"):
                await self.bridge.execute("nod", {})
        finally:
            self.bridge.start()

    async def test_invalid(self):
        before = self.bridge.sim.stand_in.arm_count
        with patch.dict(os.environ, DEVICE="unknown"), self.assertRaisesRegex(ValueError, "Mac"):
            await self.bridge.execute("point_at", {"x": 500, "y": 500, "distance_m": 2})
        with patch.dict(os.environ, DEVICE="mac", MAC_CAMERA_HFOV="60"):
            for name, args in [("jog_joint", {"joint": "head_pitch"}), ("wave", {"frames": []}), ("nod", None),
                               ("look", {"yaw_deg": 0}), ("look", {"yaw_deg": True, "pitch_deg": 5}),
                               ("look", {"yaw_deg": float("nan"), "pitch_deg": 0}),
                               ("look", {"yaw_deg": 999, "pitch_deg": 0}),
                               ("look", {"yaw_deg": 0, "pitch_deg": 5, "move_s": 0.1}),
                               ("point_at", {"x": -1, "y": 500, "distance_m": 2}),
                               ("point_at", {"x": 500, "y": 500, "distance_m": 0.2}),
                               ("point_right", {"azimuth_deg": 20, "elevation_deg": 45})]:
                with self.subTest(name=name, args=args), self.assertRaises(ValueError):
                    await self.bridge.execute(name, args)
        self.assertEqual(self.bridge.sim.stand_in.arm_count, before)
        self.assertFalse(self.bridge.frame()["motion"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
