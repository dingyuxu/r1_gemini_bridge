"""
执行层（仿真和孪生两种模式共用）：计划存盘、审核、发送前核对、100 Hz 发送、中止时平滑释放；审核页面接口。

    manager.py     ActionManager：create_plan(tool 名, 参数) → 存盘 → 审核 → 发送
    review_api.py  /review 页面和 /api/actions、/api/tools 接口
    config.py      审核开关、计划文件目录、发送前姿势核对阈值

和模式有关的只有三样东西，由 __main__.py 按 DEVICE 传给 ActionManager：
    deliver(msg)         发一条 LowCmd_：仿真 = Simulator.receive_arm_sdk；孪生 = ArmSdkPublisher.send（发布到真机 rt/arm_sdk）
    get_joint_angles()   读当前关节角（起始姿势、发送前核对用）：仿真 = Simulator.joint_angles；孪生 = 真机 rt/lowstate
    check_safe()         发送中每帧的安全检查：仿真不用；孪生 = TwinRobot.check_safe（状态断线 / 电机报错 / 跟踪误差）

计划怎么算不在这里：参数 → 动作段在 robot_view/tools/，动作段 → 帧在 robot_view/motion/。
"""
