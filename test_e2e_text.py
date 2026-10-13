"""
端到端文本测试（不需要麦克风/摄像头）：
用真实的 Live 会话 + 真实工具声明 + SIM 机器人，把一句话当成"语音"发进去，
看模型是否正确地调用 move / wave_hand / say。

用法: .venv/bin/python test_e2e_text.py "向前走一点，然后挥挥手"
"""
import asyncio
import logging
import sys

from dotenv import load_dotenv
from google.genai import types

from gemini_client import make_client, model_name
from main import HEARTBEAT_PROMPT, SYSTEM_PROMPT
from robot import TOOL_DECLARATIONS, ToolExecutor, make_backend

load_dotenv(".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")


async def main(cmd: str):
    executor = ToolExecutor(make_backend())
    client = make_client()
    config = types.LiveConnectConfig(
        response_modalities=["TEXT"],
        tools=TOOL_DECLARATIONS,
        system_instruction=types.Content(parts=[types.Part(text=SYSTEM_PROMPT)]),
    )
    print(f"model={model_name()}  cmd={cmd!r}")
    calls = []
    async with client.aio.live.connect(model=model_name(), config=config) as session:
        await session.send_client_content(
            turns=types.Content(role="user", parts=[types.Part(text=cmd)]), turn_complete=True
        )
        tool_called_this_turn = False
        done = False
        nudges_left = 2
        while not done:
          async for msg in session.receive():
            if msg.tool_call:
                tool_called_this_turn = True
                responses = []
                for call in msg.tool_call.function_calls:
                    args = dict(call.args or {})
                    calls.append((call.name, args))
                    result = await asyncio.to_thread(executor.execute, call.name, args)
                    responses.append(types.FunctionResponse(name=call.name, response=result, id=call.id))
                await session.send_tool_response(function_responses=responses)
            elif msg.server_content:
                sc = msg.server_content
                if sc.model_turn and sc.model_turn.parts:
                    for p in sc.model_turn.parts:
                        if p.text:
                            print("Model:", p.text.strip())
                if sc.turn_complete:
                    if not tool_called_this_turn:
                        # 模型停下了：模拟 main.py 的心跳推它一次；再停就视为结束
                        if nudges_left > 0:
                            nudges_left -= 1
                            print("  [heartbeat nudge]")
                            await session.send_client_content(
                                turns=types.Content(role="user", parts=[types.Part(text=HEARTBEAT_PROMPT)]),
                                turn_complete=True,
                            )
                        else:
                            done = True
                            break
                    tool_called_this_turn = False
    print("\n=== 工具调用序列 ===")
    for n, a in calls:
        print(f"  {n}({a})")
    print("✅ 通过" if calls else "❌ 模型没有调用任何工具")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "向前走一点，然后挥挥手"
    asyncio.run(asyncio.wait_for(main(cmd), 90))
