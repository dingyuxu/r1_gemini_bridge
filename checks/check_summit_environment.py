"""桌面标注与模型估计的几何映射；离线，不使用摄像头。"""
import json
import unittest

from pydantic import ValidationError

from robot_view.summit.environment import Layout, Observation, settle
from robot_view.summit.tabletop import scene_layout


class TestSceneMapping(unittest.TestCase):
    def setUp(self):
        self.table = scene_layout()['table']
        self.height = self.table['pos'][2] + self.table['size'][2]/2

    def test_custom_layout_settles(self):
        items = [Observation(label='水杯',kind='cup',box=[120,120,290,250],color='#74baee'),
                 Observation(label='本子',kind='book',box=[400,600,900,970])]
        scene = settle(Layout(items=items), self.table)
        json.dumps(scene, allow_nan=False)
        cup,book = scene['poses'].values()
        self.assertGreater(cup[0], book[0])
        self.assertGreater(cup[1], book[1])
        for obj in scene['objects']:
            pos = scene['poses'][obj['id']]
            self.assertAlmostEqual(pos[2] - obj['size'][2]/2, self.height, delta=.001)

    def test_shapes(self):
        for kind in ('pen','eraser','bottle','ball','box'):
            obj = Observation(label='示例',kind=kind,box=[0,0,155,180])
            env = settle(Layout(items=[obj]), self.table)
            self.assertAlmostEqual(env['poses']['prop_0'][2]-env['objects'][0]['size'][2]/2, self.height, delta=.001)

    def test_invalid_geometry(self):
        for box in ([22,0,11,111], [0,0,1100,900], [15,10,80,10]):
            with self.assertRaises(ValidationError):
                Observation(label='笔',kind='pen',box=box)
        with self.assertRaises(ValidationError):
            Observation(label='物品',kind='other',box=[0,0,800,800])
        with self.assertRaises(ValidationError):
            Layout(items=[Observation(label='盒子',box=[0,0,100,100])]*9)


if __name__ == '__main__':
    unittest.main(verbosity=2)
