"""展台共用的单帧 ER2 Live 请求。每次只选一个已配置的后端，不做跨服务重试。"""
from __future__ import annotations

import os
from typing import TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

from er2_live_client import Er2LiveAuthError, Er2LiveClient, Er2LiveError, parse_json_answer
from gemini_client import ER2_MODEL, make_er2_client

Response = TypeVar("Response", bound=BaseModel)


class InvalidAnswer(Exception):
    """回复格式或字段不符合本次任务的要求。"""


def backend() -> str | None:
    if os.getenv("ER2_PROXY_TOKEN", "").strip():
        return "proxy"
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if key and key not in {"your_key_here", "your-gemini-api-key-here"}:
        return "apikey"
    return None


def proxy_client() -> genai.Client:
    # 公用 CLI 客户端遇到配置错误会退出；网页只结束本会话，不回显凭据或底层错误。
    try:
        return make_er2_client()
    except SystemExit:
        raise Er2LiveAuthError("ER2 代理认证失败") from None


async def image_text(client, prompt: str, jpeg: bytes) -> str:
    """Vertex 返回 model_turn 文本，现有代理也可能在 output_transcription 中返回。"""
    async with client.live.connect(model=ER2_MODEL, config={"response_modalities": ["TEXT"]}) as session:
        await session.send_client_content(turns=types.Content(role="user", parts=[
            types.Part.from_bytes(data=jpeg, mime_type="image/jpeg"), types.Part.from_text(text=prompt),
        ]), turn_complete=True)
        transcript, text = [], []
        async for msg in session.receive():
            content = msg.server_content
            if not content:
                continue
            if content.output_transcription and content.output_transcription.text:
                transcript.append(content.output_transcription.text)
            if content.model_turn:
                text.extend(p.text for p in content.model_turn.parts or [] if p.text and not p.thought)
        return "".join(text or transcript).strip()


async def _direct(prompt: str, jpeg: bytes) -> str:
    # 与参考仓库相同的 Developer Live API。明确指定 ER2，不复用语音聊天的模型选择。
    async with genai.Client(vertexai=False, api_key=os.environ["GEMINI_API_KEY"].strip()).aio as client:
        return await image_text(client, prompt, jpeg)


async def ask_json(prompt: str, jpeg: bytes, schema: type[Response]) -> Response:
    source = backend()
    if source == "proxy":
        async with Er2LiveClient() as client:
            answer = await client.ask(prompt, image=jpeg)
    elif source == "apikey":
        answer = await _direct(prompt, jpeg)
    else:
        raise Er2LiveAuthError("尚未配置 ER2")
    try:
        return schema.model_validate(parse_json_answer(answer))
    except (Er2LiveError, ValidationError) as exc:
        raise InvalidAnswer from exc
