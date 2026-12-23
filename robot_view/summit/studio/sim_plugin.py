"""可选的独立 Studio 场景检查器：加载项目原版 R1 XML 时使用原有站立控制器。

它与展台仿真不共享状态，方便在 Studio 查看关节、碰撞体；不连接真机。
"""
from mujoco.studio import messages, plugin

from robot_view.model import R1Model, build_slot_table, check_slot_layout
from robot_view.pose import place_standing
from robot_view.sim.stand_in import StandIn


class SummitPreview(plugin.SimPlugin):
    controller = None

    @messages.handler
    def on_model(self, event: messages.PostModelEvent):
        self.controller = None
        slots = build_slot_table(event.model)
        if check_slot_layout(slots):
            return
        r1 = R1Model(event.model, slots)
        place_standing(r1, event.data)
        self.controller = StandIn(r1)

    @messages.handler
    def on_control(self, event: messages.PreStepEvent):
        if self.controller is not None:
            self.controller.apply(event.data)
