"""
robot_view 参数：模型文件在哪、真机电机槽位怎么排、网页服务监听哪里。

槽位布局是宇树固件 / SDK 定死的事实，不是让人调的；写在这里是给 model.py 加载模型时核对用。
"""
from __future__ import annotations

from pathlib import Path

# MuJoCo 场景文件：地板 + 灯光，并 include 同目录的 R1_sim.xml（R1 本体，网格在 meshes/）。
# 三者之间是相对路径引用，要挪就整个 assets/r1/ 一起挪。
# 从本文件位置（<仓库根>/robot_view/config.py）拼出绝对路径，从哪个目录启动都能找到
SCENE_XML = Path(__file__).resolve().parent.parent / "assets" / "r1" / "scene_sim.xml"

# 真机 LowState_.motor_state 的槽位总数（unitree_hg IDL 里是定长数组 [35]）
NUM_MOTOR_SLOTS = 35

# R1_sim.xml 的执行器个数。第 i 个执行器对应槽位 i，所以模型占用槽位 0..30；31..34 在模型里没有对应物
NUM_ACTUATORS = 31

# R1 的 26 个真实关节所在的槽位：
#   0–13  左腿 6 + 右腿 6 + 腰 2      15–19 左臂 5      22–26 右臂 5      29、30 头 2
# 来源：unitree_sdk2_python/example/r1/low_level/r1_low_level_example.py 的 joint_idx_in_idl。
# 0..30 里剩下的 14、20、21、27、28 是占位关节（见 model.py）
REAL_JOINT_SLOTS: tuple[int, ...] = (*range(0, 14), *range(15, 20), *range(22, 27), 29, 30)

# 加载时抽查这几个槽位的执行器名：执行器顺序一旦被改动，整张槽位表会错位，靠名字能当场发现
SLOT_NAME_SPOT_CHECKS: dict[int, str] = {15: "left_shoulder_pitch", 29: "head_pitch", 30: "head_yaw"}

# 网页打开时显示的默认姿势 = 真机 R1 站立时的关节角（弧度），按槽位给，没列出的槽位为 0（零位）。
# 数值是宇树部署配置里的 FixStand 站姿（unitree_rl_mjlab/deploy/robots/r1/config/config.yaml），
# 这里转抄自参考项目 r1_sim/sim/motion_service.py 的 FIXSTAND_POSE；原始 yaml 没有亲自核对过。
# 和真机站立时的样子对照过：上臂略向后、略向外张，肘弯，前臂向前；腿微屈。
#   正负号按模型的关节轴：肩俯仰为正 = 上臂向后；左肩横滚为正 / 右肩横滚为负 = 向外张；肘为正 = 弯曲
STAND_POSE: dict[int, float] = {
    0: -0.1, 3: 0.3, 4: -0.2,                    # 左腿：髋俯仰 / 膝 / 踝俯仰
    6: -0.1, 9: 0.3, 10: -0.2,                   # 右腿
    15: 0.35, 16: 0.18, 18: 0.87,                # 左臂：肩俯仰 / 肩横滚 / 肘
    22: 0.35, 23: -0.18, 25: 0.87,               # 右臂
}

# ---- 网页服务（.env 里 ROBOT_VIEW_HOST / ROBOT_VIEW_PORT 可覆盖）----
# 默认只监听本机：服务没有鉴权，监听 0.0.0.0 会让同一网络里的任何人都能打开
HOST = "127.0.0.1"
# 8000 被参考项目占着，这里用 8010
PORT = 8010

# 通过 WebSocket 给网页推送位姿的频率（帧/秒）。物理是 500 Hz，但屏幕刷新约 60 Hz，30 帧/秒看起来已经流畅
STREAM_HZ = 30
