"""
动作审核页面的接口（两种模式都挂到网页服务上）。页面本身是 static/review.html，打开 http://127.0.0.1:8010/review。

    GET  /review                      审核页面
    GET  /api/actions                 审核开关、发送目标、正在发送哪个、所有计划的概要（页面每 0.4 s 轮询一次）
    POST /api/actions/review          {"enabled": true|false}       切换"下发前人工审核"（只对本次运行有效）
    GET  /api/tools                   全部动作（tool）：给 LLM 的函数声明 + 给页面的表单描述（参数、范围、默认值）
    POST /api/tools/<tool 名>          参数对象，如 {"yaw_deg": 30, "pitch_deg": 10}   生成计划并存盘
                                      （以后 voice_chat 里 LLM 调用 tool 也走这个接口）
    GET  /api/actions/<编号>           一个计划的全部内容（从计划文件读）
    GET  /api/actions/<编号>/sent      发送记录里的实测关节角和跟踪误差（画"指令 vs 实测"曲线用；还没发送时为空）
    POST /api/actions/<编号>/approve   确认发送（仿真：发给仿真；孪生：发到真机 rt/arm_sdk）
    POST /api/actions/<编号>/reject    拒绝
    POST /api/actions/abort           中止正在发送的计划

出错时返回 {"detail": "原因"}：参数不对 400，没有这个计划 / 没有这个 tool 404，当前状态不允许（如正在发送、不能发送）409。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse

from ..server import STATIC_DIR
from ..tools import tool_declarations, tool_ui
from .manager import ActionError, ActionManager


def build_review_router(mgr: ActionManager) -> APIRouter:
    r = APIRouter()

    def call(fn, *args, **kw):
        """把 ActionManager 的异常翻译成 HTTP 状态码。"""
        try:
            return fn(*args, **kw)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except KeyError as e:
            raise HTTPException(404, str(e.args[0]) if e.args else "not found") from None
        except ActionError as e:
            raise HTTPException(409, str(e)) from None

    @r.get("/review")
    def review_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "review.html", headers={"Cache-Control": "no-store"})

    @r.get("/api/actions")
    def status() -> dict:
        return mgr.status()

    @r.post("/api/actions/review")
    def set_review(payload: dict = Body(...)) -> dict:
        mgr.set_review(bool(payload.get("enabled")))
        return mgr.status()

    @r.get("/api/tools")
    def tools() -> dict:
        return {"declarations": tool_declarations(), "ui": tool_ui()}

    @r.post("/api/tools/{name}")
    def create_plan(name: str, payload: dict = Body(default_factory=dict)) -> dict:
        return call(mgr.create_plan, name, payload)

    @r.post("/api/actions/abort")
    def abort() -> dict:
        mgr.abort()
        return mgr.status()

    @r.get("/api/actions/{plan_id}")
    def get_plan(plan_id: int) -> dict:
        return call(mgr.load, plan_id)

    @r.get("/api/actions/{plan_id}/sent")
    def get_sent(plan_id: int) -> dict:
        return call(mgr.sent_log, plan_id)

    @r.post("/api/actions/{plan_id}/approve")
    def approve(plan_id: int) -> dict:
        return call(mgr.approve, plan_id)

    @r.post("/api/actions/{plan_id}/reject")
    def reject(plan_id: int) -> dict:
        return call(mgr.reject, plan_id)

    return r
