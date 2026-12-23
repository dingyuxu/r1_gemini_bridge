"""仅在本机运行的展台服务。浏览器拥有摄像头，图像只在内存中处理。"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import models
from .er2 import InvalidAnswer, backend
from .models import public_error as model_error
from .planning import Plan, plan_task
from .rps import Decision, decide

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def model_request(invalid_message: str, model: str = "er2"):
    if not (backend() if model == "er2" else models.available()):
        raise HTTPException(503, "请先配置所选模型的凭据并重启服务")
    try:
        yield
    except InvalidAnswer:
        raise HTTPException(502, invalid_message) from None
    except asyncio.TimeoutError:
        raise HTTPException(504, "模型响应超时") from None
    except Exception as exc:
        log.warning("%s 请求失败：%s", model, type(exc).__name__)
        raise HTTPException(502, model_error(exc)) from None


class Hands:
    """同一台 Mac 复用 VIDEO 实例，串行处理帧，避免阻塞网页与 ER2。"""

    def __init__(self):
        self.lock = Lock()
        self.recognizer = None

    def read(self, jpeg: bytes) -> dict:
        with self.lock:
            if self.recognizer is None:
                from ingestion.gesture import GestureRecognizer
                self.recognizer = GestureRecognizer(roi=(0, 0, 1, 1))
            obs = self.recognizer.recognize(jpeg)
            return {"gesture": obs.gesture if obs else None, "landmarks": obs.landmarks if obs else []}

    def close(self):
        with self.lock:
            if self.recognizer is not None:
                self.recognizer.close()
                self.recognizer = None


async def frame(request: Request) -> bytes:
    if request.headers.get("content-type") != "image/jpeg":
        raise HTTPException(415, "请使用 JPEG 图片")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 2 * 1024 * 1024:
            raise HTTPException(413, "图片过大，请换一张照片")
        data.extend(chunk)
    if not data.startswith(b"\xff\xd8\xff") or not data.endswith(b"\xff\xd9"):
        raise HTTPException(400, "画面不完整，请重新拍摄")
    return bytes(data)


def create_app() -> FastAPI:
    from .sim_api import SimulationRoom
    hands = Hands()
    room = SimulationRoom()

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await asyncio.gather(room.close(), asyncio.to_thread(hands.close))

    app = FastAPI(lifespan=lifespan, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.get("/api/status")
    async def status():
        return models.status()

    @app.post("/api/gesture")
    async def gesture(request: Request):
        jpeg = await frame(request)
        try:
            return await asyncio.to_thread(hands.read, jpeg)
        except (Exception, SystemExit) as exc:  # 现有识别器在找不到模型时抛 SystemExit
            log.warning("手势识别不可用：%s", type(exc).__name__)
            raise HTTPException(503, "手势识别不可用，请检查 MediaPipe 和本地模型") from None

    @app.post("/api/plan")
    async def plan(request: Request, task: str = Query(min_length=1, max_length=300),
                   model: models.VisionModel = "er2") -> Plan:
        task = task.strip()
        if not task:
            raise HTTPException(400, "请输入任务")
        jpeg = await frame(request)
        async with model_request("模型没有返回完整的指令序列，请重试或简化任务", model):
            return await asyncio.wait_for(plan_task(task, jpeg, model), timeout=50)

    @app.post("/api/rps/{model}")
    async def play_rps(request: Request, model: models.VisionModel) -> Decision:
        jpeg = await frame(request)
        async with model_request("模型没有返回有效的猜拳指令", model):
            return await asyncio.wait_for(decide(jpeg, model), timeout=12)

    room.install(app)
    app.mount("/vendor", StaticFiles(directory=STATIC.parents[1] / "static/vendor"))
    app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app
