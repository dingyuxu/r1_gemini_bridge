"""
统一创建 genai.Client。

GEMINI_BACKEND=vertex  -> Vertex AI（用 gcloud ADC 登录，公司内网可用）
GEMINI_BACKEND=apikey  -> Gemini Developer API（需要 GEMINI_API_KEY）

voice_chat.py 的 Live 会话连哪个模型由 LIVE_MODEL 决定（live_model()）:
LIVE_MODEL=gemini      -> 上面那个后端的 GEMINI_MODEL（默认）                                         make_client()
LIVE_MODEL=er2         -> Gemini Robotics-ER 2 的 Live 模型，经 Cloud Run 代理 er2-live-proxy，只输出文字  make_er2_client()
"""
from __future__ import annotations

import os

import certifi
from google import genai
from google.genai import types

# Live API 走 WebSocket，python.org 版 Python 默认找不到根证书 -> 指定 certifi
os.environ.setdefault("SSL_CERT_FILE", certifi.where())

DEFAULT_MODEL = "gemini-live-2.5-flash"
# LIVE_MODEL=er2 时的模型名。代理会把模型固定成这个，客户端填什么都会被覆盖；这里的值只用来显示
ER2_MODEL = "gemini-robotics-er-2-streaming-preview"


def model_name() -> str:
    return os.getenv("GEMINI_MODEL", DEFAULT_MODEL)


def live_model() -> str:
    """.env 里的 LIVE_MODEL：gemini（默认）或 er2。"""
    value = os.getenv("LIVE_MODEL", "gemini").strip().lower()
    if value not in ("gemini", "er2"):
        raise SystemExit(f".env 里 LIVE_MODEL 只能是 gemini 或 er2（当前 {value!r}）")
    return value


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


def make_er2_client() -> genai.Client:
    """
    LIVE_MODEL=er2 用的 Client：把 SDK 的地址指到代理 er2-live-proxy 上。SDK 开 Live 会话时带的两个 header 正好是代理要的:
        x-goog-api-key = api_key           这里填代理 token（环境变量 ER2_PROXY_TOKEN），不是 Gemini API key
        Authorization  = Bearer <身份令牌>  现取（gcloud，账号由 ER2_PROXY_ACCOUNT 决定）；约 1 小时过期，只在握手时用
    凭据和 er2_live_client.py 是同一套（说明见那个文件开头、README 第 6 节）。
    只能用来开 Live 会话（client.aio.live.connect），代理不转发别的接口。阻塞：要跑一次 gcloud。
    """
    from er2_live_client import DEFAULT_URL, Er2LiveAuthError, fetch_identity_token

    proxy_token = os.getenv("ER2_PROXY_TOKEN", "").strip()
    if not proxy_token:
        raise SystemExit("LIVE_MODEL=er2 需要环境变量 ER2_PROXY_TOKEN（代理 token，只放在 shell 的环境变量里，"
                         "取值命令见 README 第 6 节）")
    try:
        identity = fetch_identity_token()
    except Er2LiveAuthError as e:
        raise SystemExit(f"LIVE_MODEL=er2：{e}") from None
    url = os.getenv("ER2_PROXY_URL", "").strip() or DEFAULT_URL
    return genai.Client(
        vertexai=False, api_key=proxy_token,
        http_options=types.HttpOptions(
            base_url="https://" + url.split("://", 1)[-1],      # SDK 要 https 地址，开 Live 会话时自己换成 wss
            headers={"Authorization": f"Bearer {identity}"},
        ),
    )
