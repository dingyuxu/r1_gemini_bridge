"""
存盘 / 审核 / 发送的参数（仿真和孪生两种模式共用）。报文频率和 release 时长在 motion/config.py，
仿真接收端自己的参数（超时、衰减）在 robot_view/sim/config.py。
"""
from __future__ import annotations

from pathlib import Path

# 下发前是否要人工审核：True = 生成的计划先存盘、停在"待审核"，在 /review 页面点"确认发送"才开始发；
# False = 生成后立即发送。审核页面上可以临时切换，只对本次运行有效，重启后回到这里的值
REVIEW_BEFORE_SEND = True

# 计划文件存放目录：每个动作计划一个 JSON（全部帧都在里面），发送时从这个文件读帧。
# 放在仓库的 tmp/ 下（.gitignore 已忽略），不会被提交；用完可以整个删掉
PLAN_DIR = Path(__file__).resolve().parent.parent.parent / "tmp" / "action_plans"

# 发送前核对：机器人当前姿势和计划的起始姿势相差超过这么多（度）就拒绝发送，要求重新生成计划。
# 预先算好的第一帧等于"生成计划那一刻"的姿势；如果之后姿势变了，直接发会让关节跳一下
START_POSE_TOL_DEG = 3.0
