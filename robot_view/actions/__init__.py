"""
动作下发（仿真和孪生两种模式共用）：报文格式、动作规划、计划存盘与审核、审核页面接口。

    arm_sdk.py     一帧 rt/arm_sdk 报文的格式
    look.py        look（转头看）→ 全部帧
    manager.py     ActionManager：存盘、审核开关、发送前核对、100 Hz 发送线程
    review_api.py  审核页面 /review 的接口
    config.py      上面这些的参数

和模式有关的只有三样东西，由 __main__.py 按 DEVICE 传给 ActionManager：
    deliver(msg)         发一条 LowCmd_：仿真 = Simulator.receive_arm_sdk；孪生 = ArmSdkPublisher.send（发布到真机 rt/arm_sdk）
    get_joint_angles()   读当前关节角（起始姿势、发送前核对用）：仿真 = Simulator.joint_angles；孪生 = 真机 rt/lowstate
    check_safe()         发送中每帧的安全检查：仿真不用；孪生 = TwinRobot.check_safe（状态断线 / 电机报错 / 跟踪误差）
"""
