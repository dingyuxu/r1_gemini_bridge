"""
统一创建 genai.Client。

GEMINI_BACKEND=vertex  -> Vertex AI（用 gcloud ADC 登录，公司内网可用）
GEMINI_BACKEND=apikey  -> Gemini Developer API（需要 GEMINI_API_KEY）
"""
from __future__ import annotations

import os

import certifi
from google import genai

# Live API 走 WebSocket，python.org 版 Python 默认找不到根证书 -> 指定 certifi
os.environ.setdefault("SSL_CERT_FILE", certifi.where())

DEFAULT_MODEL = "gemini-live-2.5-flash"


def model_name() -> str:
    return os.getenv("GEMINI_MODEL", DEFAULT_MODEL)


def make_client() -> genai.Client:
    backend = os.getenv("GEMINI_BACKEND", "vertex").lower()
    if backend == "vertex":
        os.environ.pop("GEMINI_API_KEY", None)  # 避免 SDK 误把 AI Studio key 当 Vertex key
        project = os.getenv("GOOGLE_CLOUD_PROJECT")
        location = os.getenv("GOOGLE_CLOUD_LOCATION", "global")
        if not project:
            raise SystemExit("GEMINI_BACKEND=vertex 需要在 .env 里设置 GOOGLE_CLOUD_PROJECT")
        return genai.Client(vertexai=True, project=project, location=location)

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key or api_key == "your_key_here":
        raise SystemExit("GEMINI_BACKEND=apikey 需要在 .env 里设置 GEMINI_API_KEY")
    return genai.Client(api_key=api_key)
