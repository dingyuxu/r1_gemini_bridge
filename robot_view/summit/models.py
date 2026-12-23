"""展台模型目录。模型 ID、项目、区域仅由服务端指定，不修改全局密钥。"""
from __future__ import annotations

import asyncio
import os
from typing import Literal, TypeVar

from google import genai
from google.auth.exceptions import GoogleAuthError
from google.genai import types
from google.genai.errors import APIError
from pydantic import BaseModel, ValidationError
from websockets.exceptions import InvalidStatus

from er2_live_client import Er2LiveAuthError, Er2LiveError, parse_json_answer
from gemini_client import model_name
from . import er2

Response = TypeVar("Response", bound=BaseModel)
# 浏览器只传目录中的短名称，实际模型 ID 和 API 类型由服务端决定。
MultimodalModel = Literal["helium", "flash", "pro"]
VisionModel = Literal[MultimodalModel, "er2"]


def provider() -> str:
    return os.getenv("GEMINI_BACKEND", "vertex").strip().lower()


def available() -> bool:
    if provider() == "vertex":
        return os.getenv("GOOGLE_CLOUD_PROJECT", "").strip() not in ("", "your-gcp-project-id")
    return provider() == "apikey" and os.getenv("GEMINI_API_KEY", "").strip() not in ("", "your_key_here", "your-gemini-api-key-here")


def text_models() -> dict[MultimodalModel, str]:
    return {
        "helium": os.getenv("SUMMIT_HELIUM_MODEL") or "gemini-helium",
        "flash": os.getenv("SUMMIT_FLASH_MODEL") or os.getenv("CHECK_MODEL") or "gemini-2.5-flash",
        "pro": os.getenv("SUMMIT_PRO_MODEL") or "gemini-2.5-pro",
    }


def status() -> dict:
    # 这是本地配置状态，不代表模型在当前地区开放或账号已有权限。
    return {"configured": bool(er2.backend()), "google": available(), "provider": provider(),
            "live": model_name(), "models": text_models()}


class NotConfigured(Exception):
    pass


def google_client() -> genai.Client:
    if not available():
        raise NotConfigured
    if provider() == "vertex":
        # 调用方在线程池中初始化，避免 Live 握手时同步刷 ADC 阻塞仿真帧。
        import google.auth
        from google.auth.transport.requests import Request
        credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        if not credentials.valid:
            credentials.refresh(Request())
        return genai.Client(vertexai=True, credentials=credentials, project=os.environ["GOOGLE_CLOUD_PROJECT"],
                            location=os.getenv("GOOGLE_CLOUD_LOCATION") or "global")
    return genai.Client(vertexai=False, api_key=os.environ["GEMINI_API_KEY"].strip())


def public_error(error: Exception) -> str:
    # 只返回固定文案。SDK 消息里可能带账户、地址或请求内容。
    if isinstance(error, (NotConfigured, Er2LiveAuthError)):
        return "所选模型尚未配置或认证失败，请检查服务端凭据"
    if isinstance(error, GoogleAuthError):
        return "Vertex AI 身份认证失败，请确认本机应用默认凭据和项目权限"
    if isinstance(error, asyncio.TimeoutError):
        return "模型响应超时，请稍后重试"
    if isinstance(error, InvalidStatus):
        return _request_error(error.response.status_code, '')
    if isinstance(error, APIError):
        return _request_error(error.code, str(error).lower())
    return "模型服务暂时不可用，请检查网络和服务配置"


def _request_error(code, reason: str) -> str:
    # SDK 既可能抛 HTTP 状态码，也可能抛 Live 的 WebSocket 关闭码。
    # reason 仅用于匹配固定文案，不能回显：可能含项目路径、账号、token 或输入内容。
    prefix = ''
    if isinstance(code, int) and 100 <= code < 5000:
        prefix = f"[{'WS' if code >= 1000 else 'HTTP'} {int(code)}] "
    if 'location is not supported' in reason or 'unsupported user location' in reason:
        detail = '当前地区不支持此 API，请联系服务管理员'
    elif 'service_disabled' in reason or 'has not been used in project' in reason:
        detail = '服务未启用，请项目管理员检查 Vertex AI API 是否已开启'
    elif 'billing_disabled' in reason:
        detail = '项目计费未启用，请联系项目管理员'
    elif 'user_project_denied' in reason or 'serviceusage.services.use' in reason:
        detail = '请管理员确认当前身份对配额项目具有 serviceusage.services.use 权限'
    elif code == 429 or 'quota' in reason or 'resource_exhausted' in reason:
        detail = '模型调用配额不足或请求过于频繁，请稍后再试'
    elif 'api key' in reason or 'api_key_invalid' in reason:
        detail = 'Gemini API 密钥未通过校验，请检查配置后重启展台服务'
    elif code == 401 or 'unauthenticated' in reason:
        detail = '服务未接受身份凭据，请确认登录状态和账号'
    elif 'aiplatform.endpoints.predict' in reason:
        detail = '请管理员检查当前身份在目标项目上的 aiplatform.endpoints.predict 权限及资源是否存在'
    elif code == 404 or 'not found' in reason or 'not_found' in reason:
        detail = '未找到所选模型或项目不可见，请核对模型 ID、区域可用性及项目访问权限'
    elif code == 403 or any(s in reason for s in ('permission', 'not allowed', 'access denied')):
        detail = '请求被拒绝，请管理员检查当前账号的项目权限及该模型的访问授权'
    elif code in (1007, 1008, 400) or 'invalid_argument' in reason:
        detail = '模型拒绝了请求，请检查所选模型支持的输入、输出和工具参数'
    else:
        detail = '模型服务暂时不可用，请检查网络和服务配置'
    return prefix + detail


async def generate(model: MultimodalModel, prompt: str, schema: type[Response], *, jpeg: bytes | None = None,
                   audio: bytes | None = None) -> Response:
    model_id = text_models()[model]
    parts = []
    if jpeg:
        parts.append(types.Part.from_bytes(data=jpeg, mime_type="image/jpeg"))
    if audio:
        parts.append(types.Part.from_bytes(data=audio, mime_type="audio/wav"))
    parts.append(types.Part.from_text(text=prompt))
    client = await asyncio.to_thread(google_client)
    async with client.aio as api:
        result = await api.models.generate_content(model=model_id, contents=types.Content(role="user", parts=parts),
                                                  config=types.GenerateContentConfig(response_mime_type="application/json"))
    try:
        return schema.model_validate(parse_json_answer(result.text or ""))
    except (Er2LiveError, ValidationError) as exc:
        raise er2.InvalidAnswer from exc
