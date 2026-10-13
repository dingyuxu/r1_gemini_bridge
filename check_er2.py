"""
Stage 1 验收脚本：确认 Gemini Robotics-ER 2 可以通过 Live(流式) 接口调用。

依次检查:
  1. 非流式 ER 2  (gemini-robotics-er-2-preview)            -> generate_content
  2. 流式   ER 2  (gemini-robotics-er-2-streaming-preview)  -> live.connect + 一次工具调用

用法:  .venv/bin/python check_er2.py
通过后把 .env 里 GEMINI_MODEL 改成 gemini-robotics-er-2-streaming-preview 即可。
"""
import asyncio
import os

from dotenv import load_dotenv
from google.genai import types

load_dotenv(".env")
from gemini_client import make_client  # noqa: E402

ER2 = "gemini-robotics-er-2-preview"
ER2_STREAM = "gemini-robotics-er-2-streaming-preview"


def check_generate(client):
    try:
        r = client.models.generate_content(model=ER2, contents="Reply exactly: READY")
        print(f"✅ 非流式 {ER2}: {r.text.strip()[:30]}")
        return True
    except Exception as e:
        print(f"❌ 非流式 {ER2}: {type(e).__name__} {str(e)[:160]}")
        return False


async def check_live(client):
    tools = [{"function_declarations": [{
        "name": "wave_hand", "description": "Wave hand.", "behavior": "BLOCKING",
        "parameters": {"type": "OBJECT", "properties": {}}}]}]
    cfg = types.LiveConnectConfig(response_modalities=["TEXT"], tools=tools)
    try:
        async with client.aio.live.connect(model=ER2_STREAM, config=cfg) as s:
            await s.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text="Please wave your hand.")]),
                turn_complete=True)
            got_tool = False
            async for msg in s.receive():
                if msg.tool_call:
                    got_tool = True
                    await s.send_tool_response(function_responses=[
                        types.FunctionResponse(name=c.name, response={"status": "ok"}, id=c.id)
                        for c in msg.tool_call.function_calls])
                if msg.server_content and msg.server_content.turn_complete:
                    break
        print(f"✅ 流式 {ER2_STREAM}: 连接成功, tool_call={'收到' if got_tool else '未收到'}")
        return True
    except Exception as e:
        print(f"❌ 流式 {ER2_STREAM}: {type(e).__name__} {str(e)[:160]}")
        return False


if __name__ == "__main__":
    print(f"backend={os.getenv('GEMINI_BACKEND', 'vertex')} project={os.getenv('GOOGLE_CLOUD_PROJECT')} "
          f"location={os.getenv('GOOGLE_CLOUD_LOCATION', 'global')}")
    client = make_client()
    ok1 = check_generate(client)
    ok2 = asyncio.run(asyncio.wait_for(check_live(client), 60))
    if ok2:
        print(f"\n🎉 Stage 1 通过：把 .env 的 GEMINI_MODEL 改成 {ER2_STREAM}")
    else:
        print("\n⛔ Stage 1 未通过。ER 2 当前对本后端/网络不可用，见 README「Stage 1」。")
