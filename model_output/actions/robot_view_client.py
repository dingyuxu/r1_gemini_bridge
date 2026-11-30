"""
Gemini 的 tool call → robot_view 的动作接口。voice_chat 自己不碰 rt/arm_sdk：动作的规划、审核、发送全在 robot_view 一个进程里。

    启动时   load_robot_tools()
               GET  {ROBOT_VIEW_URL}/api/tools → 每个 tool 的函数声明（名字、描述、参数范围）
               → types.FunctionDeclaration 列表，放进 LiveConnectConfig.tools；robot_view 没开就返回 []（不挂动作工具）

    对话中   Gemini 决定调用 look(yaw_deg=30, pitch_deg=0)
               model_output.receive_from_gemini 收到 tool_call → handle_tool_call(session, tool_call)
               POST {ROBOT_VIEW_URL}/api/tools/look  {"yaw_deg": 30, "pitch_deg": 0}
                 robot_view：读当前姿态 → 算帧 → 存盘 →
                   审核开（默认）：停在"待审核"，要人在 http://127.0.0.1:8010/review 点"确认发送"才动
                   审核关：立即开始发送（发给仿真或真机，由 robot_view 的 DEVICE 决定）
               → session.send_tool_response(...)，把结果（计划编号、状态、实际生效的参数、警告 / 错误）告诉 Gemini，
                 它据此用语音告诉用户"已经转过去了" / "等你在审核页面确认" / "做不到，因为…"

这里不会替人点"确认发送"：审核开关由 robot_view 管，人工审核开着时 LLM 发起的动作也必须经过人工确认。
只转发启动时从声明里拿到的名字：robot_view 的调试动作（如 jog_joint）不在声明里，LLM 就算编出这个名字也会被拒绝。
不等动作做完就回复：生成计划只要几十毫秒，动作本身要几秒，Gemini 不用干等。
"""
from __future__ import annotations

import asyncio
import json
import logging
import urllib.error
import urllib.request
from typing import Callable, Optional

from google.genai import types

from . import config

log = logging.getLogger("llm.actions")

_ALLOWED: set[str] = set()      # 启动时从 robot_view 声明里拿到的 tool 名；只转发这些

STATUS_TEXT = {"pending": "待审核", "sending": "发送中", "done": "已完成", "rejected": "已拒绝", "aborted": "已中止",
               "failed": "失败"}


def _http(method: str, path: str, body: Optional[dict] = None) -> tuple[int, dict]:
    """同步 HTTP（在线程里调用）。返回（状态码, JSON）；连不上抛 OSError。"""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(config.ROBOT_VIEW_URL + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT_S) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:            # 400 / 404 / 409：robot_view 给了原因
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {"detail": str(e)}


def load_robot_tools() -> list[types.FunctionDeclaration]:
    """从 robot_view 读全部动作的函数声明。robot_view 没开 / 出错时返回 []，语音对话照常进行，只是不能动。"""
    try:
        code, body = _http("GET", "/api/tools")
    except OSError as e:
        log.warning("🦾 连不上 robot_view（%s：%s），本次不挂动作工具；要让 Gemini 能动，先启动 python -m robot_view",
                    config.ROBOT_VIEW_URL, e)
        return []
    if code != 200:
        log.warning("🦾 robot_view /api/tools 返回 %s：%s，本次不挂动作工具", code, body)
        return []
    decls = [types.FunctionDeclaration(name=d["name"], description=d["description"],
                                       parameters=types.Schema(**d["parameters"]))
             for d in body.get("declarations", [])]
    _ALLOWED.clear()
    _ALLOWED.update(d.name for d in decls)
    log.info("🦾 已挂动作工具（robot_view %s）：%s", config.ROBOT_VIEW_URL, ", ".join(d.name for d in decls) or "无")
    return decls


def _result_for_llm(summary: dict) -> dict:
    """robot_view 的计划概要 → 给 Gemini 的结果（字段尽量少，附一句英文说明让它知道该怎么跟用户说）。"""
    status = summary.get("status")
    note = {
        "pending": "The motion plan was created but is waiting for a human to approve it on the review page. "
                   "The robot has NOT moved yet; tell the user it is waiting for confirmation.",
        "sending": "The robot is executing the motion now.",
        "done": "The motion has finished.",
    }.get(status, f"The motion did not start (status: {status}).")
    out = {"plan_id": summary.get("id"), "status": status, "effective": summary.get("effective"),
           "duration_s": summary.get("duration_s"), "note": note}
    if summary.get("warnings"):
        out["warnings"] = summary["warnings"]
    if summary.get("error"):
        out["error"] = summary["error"]
    return out


def _overlay_caption(args: dict, code: Optional[int], body: dict) -> str:
    """标点图左下角的一行字（只能英文：OpenCV 画不了中文）。"""
    def num(k):
        try:
            return f"{float(args.get(k)):g}"
        except (TypeError, ValueError):
            return "?"
    head = f"point_at x={num('x')} y={num('y')} d={num('distance_m')}m"
    if code != 200:
        return f"{head} -> rejected" + (f" (HTTP {code})" if code else " (robot_view unreachable)")
    eff = body.get("effective") or {}
    return f"{head} -> az={eff.get('azimuth_deg')} el={eff.get('elevation_deg')} plan #{body.get('id')} {body.get('status')}"


async def _save_point_overlay(frame: Optional[bytes], args: dict, code: Optional[int], body: dict) -> None:
    """point_at 调试：把模型给的 (x, y) 标在它最后看到的那一帧上存盘。没有帧 / 没开 POINT_DUMP_DIR / 参数不是数字时跳过。"""
    if not frame or not config.POINT_DUMP_DIR:
        return
    try:
        x, y = float(args["x"]), float(args["y"])
    except (KeyError, TypeError, ValueError):
        return
    from .point_overlay import save_point_overlay      # 用到时才导入 cv2
    path = await asyncio.to_thread(save_point_overlay, frame, x, y, config.POINT_DUMP_DIR,
                                   _overlay_caption(args, code, body))
    if path:
        print(f"   🎯 标点图：{path}", flush=True)


async def _call_one(fc: types.FunctionCall, latest_frame: Optional[Callable[[], Optional[bytes]]] = None
                    ) -> types.FunctionResponse:
    args = dict(fc.args or {})
    if fc.name not in _ALLOWED:                     # 不在声明里的名字一律不转发（调试动作只能在审核页面用）
        print(f"\n🦾 调用 {fc.name} {args} → 拒绝：不是给 LLM 的动作", flush=True)
        return types.FunctionResponse(id=fc.id, name=fc.name,
                                      response={"error": f"{fc.name} is not an available tool"})
    # point_at：先记下模型此刻最后看到的那一帧（它给的 x, y 就是相对这一帧说的），HTTP 之后再标点存盘
    frame = latest_frame() if (fc.name == "point_at" and latest_frame) else None
    try:
        code, body = await asyncio.to_thread(_http, "POST", f"/api/tools/{fc.name}", args)
    except OSError as e:
        print(f"\n🦾 调用 {fc.name} {args} → 连不上 robot_view：{e}", flush=True)
        await _save_point_overlay(frame, args, None, {})
        return types.FunctionResponse(id=fc.id, name=fc.name,
                                      response={"error": f"motion control (robot_view) is not reachable: {e}"})
    if code == 200:
        print(f"\n🦾 调用 {fc.name} {args} → 计划 #{body.get('id')} {STATUS_TEXT.get(body.get('status'), body.get('status'))}"
              + (f"（{len(body['warnings'])} 条警告）" if body.get("warnings") else ""), flush=True)
        await _save_point_overlay(frame, args, code, body)
        return types.FunctionResponse(id=fc.id, name=fc.name, response=_result_for_llm(body))
    detail = body.get("detail", body)
    print(f"\n🦾 调用 {fc.name} {args} → 被拒绝（HTTP {code}）：{detail}", flush=True)
    await _save_point_overlay(frame, args, code, body)
    return types.FunctionResponse(id=fc.id, name=fc.name, response={"error": str(detail)})


async def handle_tool_call(session, tool_call: types.LiveServerToolCall,
                           latest_frame: Optional[Callable[[], Optional[bytes]]] = None) -> None:
    """
    处理一条 tool_call（可能含多个函数调用），按顺序调 robot_view，然后一次性把结果回给 Gemini。
    latest_frame: 返回模型最后看到的那一帧 JPEG（voice_chat 传入）；point_at 用它存标点调试图，不传就不存。
    """
    responses = [await _call_one(fc, latest_frame) for fc in (tool_call.function_calls or [])]
    if responses:
        await session.send_tool_response(function_responses=responses)
