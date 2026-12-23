"""DEVICE=mac .venv/bin/python -m checks.check_summit_tabletop：只在独立的本地模拟器中离线步进。"""
import json
import unittest
from unittest.mock import patch

import mujoco
import numpy as np

from robot_view.model import load_r1
from robot_view.summit import tabletop


class TestTabletop(unittest.TestCase):
    def test_preview(self):
        with patch.object(tabletop, "load_r1", side_effect=AssertionError("静态预览不应编译 R1")):
            scene = tabletop.scene_layout()
            sizes = {o["id"]: np.array(o["size"]) for o in scene["objects"]}
            table = scene["table"]
            c, half = np.array(table["pos"]), np.array(table["size"]) / 2
            for name, size in sizes.items():
                center = np.array(scene["poses"][name][:3])
                self.assertAlmostEqual(center[2] - size[2]/2, c[2] + half[2])
                self.assertTrue(np.all(np.abs(center[:2] - c[:2]) + size[:2]/2 < half[:2]))
                for other in sizes.keys() - {name}:
                    gap = np.abs(center[:2] - scene["poses"][other][:2]) - (size + sizes[other])[:2]/2
                    self.assertGreater(gap.max(), 0)
            table["pos"][0] = 0
            self.assertNotEqual(tabletop.scene_layout()["table"]["pos"][0], 0)
            with self.assertRaises(ValueError):
                tabletop.build_rollout("cup")

    def _run(self, item):
        rollout = tabletop.build_rollout(item)
        json.dumps(rollout, allow_nan=False)
        frames = rollout["frames"]
        print(f"\n{item} {len(frames)} 帧、{frames[-1]['t']}s；{rollout.get('measurements')}")
        self.assertTrue(rollout["verified"])
        self.assertEqual(sorted(set(f["step"] for f in frames)), list(range(6)))
        self.assertTrue(all(sum(f["step"] == i for f in frames) >= 20 for i in range(6)))
        np.testing.assert_allclose(np.diff([f["t"] for f in frames]), 0.04, atol=1e-6)
        self.assertEqual([f["step"] for f in frames], sorted(f["step"] for f in frames))
        r1 = load_r1()
        wrist = r1.model.body("right_wrist_roll_link").id
        points = []
        for f in frames:
            self.assertEqual(len(f["xpos"]), 3 * r1.model.nbody)
            self.assertEqual(len(f["xquat"]), 4 * r1.model.nbody)
            self.assertTrue(0 <= f["grip"] <= 1)
            self.assertIn("head_yaw", f["joints_deg"])
            self.assertIn("right_shoulder_pitch", f["joints_deg"])
            if f["grip"] == 1:
                rot = np.zeros(9)
                mujoco.mju_quat2Mat(rot, np.array(f["xquat"][4*wrist:4*wrist+4]))
                origin = f["xpos"][3*wrist:3*wrist+3]
                tcp = origin + rot.reshape(3, 3) @ np.array([0.168, 0.062, 0])
                points.append(np.linalg.norm(tcp - f["objects"][item][:3]))
        self.assertLess(max(points), 0.01, "拿起后物体应全程跟随实测掌心")
        self.assertGreater(len(points), 40)
        xyz = np.array([f["objects"][item][:3] for f in frames])
        self.assertGreater(xyz[:, 2].max() - xyz[0, 2], 0.08)
        self.assertLess(np.max(np.linalg.norm(np.diff(xyz, axis=0), axis=1)), 0.03, "物体不能瞬移")
        self.assertEqual((frames[0]["grip"], frames[-1]["grip"]), (0, 0))
        stationary = "eraser" if item == "pen" else "pen"
        np.testing.assert_allclose(frames[-1]["objects"][stationary][:3], frames[0]["objects"][stationary][:3], atol=0.001)
        size = {o["id"]: np.array(o["size"]) for o in rollout["objects"]}
        book = frames[-1]["objects"]["book"]
        self.assertAlmostEqual(xyz[-1, 2], book[2] + (size["book"][2] + size[item][2])/2, delta=0.001)
        self.assertTrue(np.all(np.abs(xyz[-1, :2] - book[:2]) < (size["book"][:2] - size[item][:2])/2))
        self.assertLess(np.ptp(xyz[-25:], axis=0).max(), 0.0002)
        for name, before in frames[0]["joints_deg"].items():
            self.assertAlmostEqual(frames[-1]["joints_deg"][name], before, delta=2, msg=name)

    def test_missed_grasp(self):
        # 同一段动作，故意把目标移开：距离不够近就不能绑定。
        with patch.dict(tabletop._XY, pen=(0.391, -0.26)), self.assertRaisesRegex(ValueError, "抓取失败"):
            tabletop.build_rollout("pen")

    def test_missed_book(self):
        # 书挪开后笔应该掉回桌面，不能因完成了动作而宣称成功。
        with patch.dict(tabletop._XY, book=(0.424, 0.15)):
            rollout = tabletop.build_rollout("pen")
        self.assertFalse(rollout["verified"])
        self.assertAlmostEqual(rollout["frames"][-1]["objects"]["pen"][2], 0.728, delta=0.001)

    def test_pen(self):
        self._run("pen")

    def test_eraser(self):
        self._run("eraser")


if __name__ == "__main__":
    unittest.main(verbosity=2)
