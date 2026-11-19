"""
LLM 动作调用的参数：robot_view 在哪、等多久。
"""
from __future__ import annotations

import os

# robot_view 的地址：和 robot_view 读同一份 .env 的 ROBOT_VIEW_HOST / ROBOT_VIEW_PORT（默认 127.0.0.1:8010）。
# robot_view 监听 0.0.0.0 时，本机用 127.0.0.1 访问
_host = os.getenv("ROBOT_VIEW_HOST", "127.0.0.1")
ROBOT_VIEW_URL = f"http://{'127.0.0.1' if _host in ('0.0.0.0', '') else _host}:{os.getenv('ROBOT_VIEW_PORT', '8010')}"

# 一次 HTTP 请求最多等多久（秒）。生成计划只是算帧 + 写文件，正常几十毫秒；等太久会让 Gemini 那一轮卡住
HTTP_TIMEOUT_S = 3.0
