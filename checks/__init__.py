"""
检查脚本：手动运行、确认某条链路通不通 / 某个模块对不对。运行时代码（voice_chat.py、robot_view）不 import 这里的任何东西，
删掉也不影响功能。

在仓库根目录用 -m 运行（这样脚本里 import ingestion / robot_view / gemini_client 才找得到）：
    .venv/bin/python -m checks.check_api            Gemini 连通性（会真的调一次 Gemini API）
    .venv/bin/python -m checks.check_r1_mic         R1 麦克风链路（要连真机：DDS 话题、组播音频、ASR 文字，只读）
    .venv/bin/python -m checks.check_mujoco_model   R1 模型和槽位表（离线）
    .venv/bin/python -m checks.check_sim            本地仿真能否站稳（离线）
    .venv/bin/python -m checks.check_actions        动作下发：规划 / 存盘 / 审核 / 发送 / 仿真执行（离线）
    .venv/bin/python -m checks.check_twin           真机链路：假机器人回环测试（lo0、DDS 域 1，不碰真机）
    .venv/bin/python -m checks.check_rps            石头剪刀布：数手指规则 / 出拳逻辑 / 灵巧手驱动 / 主循环（不开相机、不连灵巧手）
    .venv/bin/python -m checks.check_revo2_hand     Revo 2 灵巧手（要连着灵巧手，手指会动）：设备信息 + 慢速摆一遍手势；--fast 再量全速到位时间
"""
