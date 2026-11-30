"""
LLM 发起的机器人动作：Gemini tool call → robot_view 的 /api/tools 接口（规划、审核、发送都在 robot_view 里）。

    robot_view_client.py   load_robot_tools()（启动时读函数声明）、handle_tool_call()（执行调用并回复 Gemini）
    point_overlay.py       point_at 调试：把模型给的画面位置标在它看到的那一帧上存盘
    config.py              robot_view 地址、HTTP 超时、标点图目录
"""
from .robot_view_client import handle_tool_call, load_robot_tools

__all__ = ["handle_tool_call", "load_robot_tools"]
