"""
动作审核页面的接口（两种模式都挂到网页服务上）。页面本身是 static/review.html，打开 http://127.0.0.1:8010/review。

    GET  /review                      审核页面
    GET  /api/actions                 审核开关、发送目标、正在发送哪个、所有计划的概要（页面每 0.4 s 轮询一次）
    POST /api/actions/review          {"enabled": true|false}       切换"下发前人工审核"（只对本次运行有效）
    POST /api/actions/look            {"yaw_deg", "pitch_deg", "move_s", "hold_s"}   生成 look 计划并存盘
    GET  /api/actions/<编号>           一个计划的全部内容（从计划文件读）
    POST /api/actions/<编号>/approve   确认发送（仿真：发给仿真；孪生：发到真机 rt/arm_sdk）
    POST /api/actions/<编号>/reject    拒绝
    POST /api/actions/abort           中止正在发送的计划

出错时返回 {"detail": "原因"}：参数不对 400，没有这个计划 404，当前状态不允许（如正在发送、不能发送）409。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import FileResponse

from ..server import STATIC_DIR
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

    @r.post("/api/actions/look")
    def create_look(payload: dict = Body(...)) -> dict:
        args = {k: payload[k] for k in ("yaw_deg", "pitch_deg", "move_s", "hold_s") if payload.get(k) not in (None, "")}
        if "yaw_deg" not in args or "pitch_deg" not in args:
            raise HTTPException(400, "yaw_deg 和 pitch_deg 必填")
        return call(mgr.create_look, **args)

    @r.post("/api/actions/abort")
    def abort() -> dict:
        mgr.abort()
        return mgr.status()

    @r.get("/api/actions/{plan_id}")
    def get_plan(plan_id: int) -> dict:
        return call(mgr.load, plan_id)

    @r.post("/api/actions/{plan_id}/approve")
    def approve(plan_id: int) -> dict:
        return call(mgr.approve, plan_id)

    @r.post("/api/actions/{plan_id}/reject")
    def reject(plan_id: int) -> dict:
        return call(mgr.reject, plan_id)

    return r
