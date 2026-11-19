"""
通用轨迹层：动作段 → 每 10 ms 一帧的 rt/arm_sdk 报文。和具体动作（look / 举手 …）无关，也不关心发给仿真还是真机。

    joints.py    13 个 arm_sdk 关节表：名字 ↔ 槽位、软限位、限速、kp / kd
    planner.py   plan_motion(当前姿态, 动作段列表) → 全部帧 + warnings（enable → 各段 move / hold → release）
    arm_sdk.py   一帧 → 完整的 unitree_hg LowCmd_
    config.py    报文频率、release 时长、motor_cmd.mode

上面一层是 robot_view/tools/（给 LLM / 页面的动作，参数 → 动作段），下面一层是 robot_view/execution/（存盘、审核、发送）。
"""
