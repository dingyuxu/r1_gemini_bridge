"""
网页服务：把 R1 的 3D 场景交给浏览器，并持续推送每一帧各 body 的位姿。

    浏览器                                         本服务（FastAPI，默认 127.0.0.1:8010）
    ──────                                         ──────────────────────────────────────
    GET /                       ──────────────▶    static/index.html
    GET /static/app.js、vendor/ ──────────────▶    前端代码 + three.js（本地文件，不走 CDN）
    GET /api/scene              ──────────────▶    scene_export.export_scene()：body / 几何体 / 网格清单
                                                   + 当前一帧位姿（页面一打开就有东西可画）+ 模式
    GET /api/mesh/<i>  ×42      ──────────────▶    scene_export.mesh_binary()：第 i 个网格的三角形
    WS  /ws                     ◀── 每 1/STREAM_HZ 秒 ──  get_frame()：{"t", "rtf", "xpos", "xquat"}（JSON）

服务本身不知道位姿从哪来，只管调用 get_frame()：
    本地仿真  get_frame = Simulator.frame   物理线程不停在算，每次取到的都是最新的
    静态      get_frame 返回同一帧          画面不动
所以两种模式共用同一个服务和同一个网页。

没有鉴权，所以默认只监听 127.0.0.1（见 __main__.py / config.py）。
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Callable

import mujoco
from fastapi import FastAPI, HTTPException, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import config
from .scene_export import mesh_binary

log = logging.getLogger("robot_view.web")
STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(model: mujoco.MjModel, scene: dict, get_frame: Callable[[], dict], mode: str,
               lifespan=None) -> FastAPI:
    """
    model     : 已加载的 MjModel（给 /api/mesh 取网格用）
    scene     : export_scene(model) 的结果
    get_frame : 返回当前一帧 {"t", "rtf", "xpos", "xquat"}（可带 "hand"）；会被频繁调用，要快
    mode      : 显示在网页上的模式，"sim"（本地仿真）/ "twin"（数字孪生）
    lifespan  : 可选 FastAPI lifespan（用于随服务启停灵巧手连接）
    """
    app = FastAPI(title="R1 robot_view", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    period = 1.0 / config.STREAM_HZ

    @app.get("/")
    async def index() -> FileResponse:
        # no-store：改了前端文件后刷新就能看到，不会被浏览器缓存的旧页面挡住
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/scene")
    async def get_scene() -> JSONResponse:
        return JSONResponse({**scene, "mode": mode, "stream_hz": config.STREAM_HZ, "poses": get_frame()})

    @app.get("/api/mesh/{mesh_id}")
    async def get_mesh(mesh_id: int) -> Response:
        if not 0 <= mesh_id < model.nmesh:
            raise HTTPException(404, f"没有第 {mesh_id} 个网格（共 {model.nmesh} 个）")
        return Response(mesh_binary(model, mesh_id), media_type="application/octet-stream")

    @app.websocket("/ws")
    async def stream(ws: WebSocket) -> None:
        # 每个浏览器标签页一条连接，各自按 STREAM_HZ 推送；浏览器关掉后 send 会抛异常，循环就结束
        await ws.accept()
        log.info("网页已连接 %s", ws.client)
        try:
            while True:
                await ws.send_text(json.dumps(get_frame()))
                await asyncio.sleep(period)
        except Exception:   # noqa: BLE001  连接断开（WebSocketDisconnect / ConnectionClosed 等）
            pass
        log.info("网页已断开 %s", ws.client)

    return app
