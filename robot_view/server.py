"""
网页服务：把 R1 的 3D 场景交给浏览器。目前是"最小能看到"的版本——只发一帧静止的姿势，没有推流。

    浏览器                                         本服务（FastAPI，默认 127.0.0.1:8010）
    ──────                                         ──────────────────────────────────────
    GET /                       ──────────────▶    static/index.html
    GET /static/app.js、vendor/ ──────────────▶    前端代码 + three.js（本地文件，不走 CDN）
    GET /api/scene              ──────────────▶    scene_export.export_scene()：body / 几何体 / 网格清单
                                                   + 启动时算好的那一帧各 body 位姿
    GET /api/mesh/<i>  ×42      ──────────────▶    scene_export.mesh_binary()：第 i 个网格的三角形

场景和位姿都在启动时算好、缓存在内存里，请求来了直接返回，不碰 MjData，所以不需要加锁。
以后要让画面动起来，再加一条 WebSocket 每帧推位姿。

没有鉴权，所以默认只监听 127.0.0.1（见 __main__.py / config.py）。
"""
from __future__ import annotations

from pathlib import Path

import mujoco
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .scene_export import mesh_binary

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(model: mujoco.MjModel, scene: dict, poses: dict) -> FastAPI:
    """
    model : 已加载的 MjModel（给 /api/mesh 取网格用）
    scene : export_scene(model) 的结果
    poses : body_poses(data) 的结果——调用方 mj_forward 之后算好的一帧
    """
    app = FastAPI(title="R1 robot_view", docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    scene_payload = {**scene, "poses": poses}

    @app.get("/")
    async def index() -> FileResponse:
        # no-store：改了前端文件后刷新就能看到，不会被浏览器缓存的旧页面挡住
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/scene")
    async def get_scene() -> JSONResponse:
        return JSONResponse(scene_payload)

    @app.get("/api/mesh/{mesh_id}")
    async def get_mesh(mesh_id: int) -> Response:
        if not 0 <= mesh_id < model.nmesh:
            raise HTTPException(404, f"没有第 {mesh_id} 个网格（共 {model.nmesh} 个）")
        return Response(mesh_binary(model, mesh_id), media_type="application/octet-stream")

    return app
