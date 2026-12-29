"""仅在本机运行的展台服务。浏览器拥有摄像头，图像只在内存中处理。"""
from __future__ import annotations

import asyncio
import hashlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from threading import RLock

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import models, scoreboard
from .er2 import InvalidAnswer, backend
from .models import public_error as model_error
from .planning import PROMPT, Plan
from .prepare_vision import ASSETS, DIRECTORY

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def model_request(invalid_message: str, model: models.Stream | str = "er2"):
    if isinstance(model, models.Stream):
        if not model.enabled:
            raise HTTPException(503, model.reason)
        model = model.key
    elif not (backend() if model == "er2" else models.available()):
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
        self.lock = RLock()
        self.recognizer = None

    def prepare(self):
        with self.lock:
            if self.recognizer is None:
                from ingestion.gesture import GestureRecognizer
                self.recognizer = GestureRecognizer(roi=(0, 0, 1, 1))

    def read(self, jpeg: bytes) -> dict:
        with self.lock:
            self.prepare()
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


def install_ui(app: FastAPI, root: Path):
    # Relative imports, dynamic imports, workers and CSS share one build ID. Changing
    # only main.js?suffix would still let browsers reuse old imported modules.
    assets = {p.name: p for p in sorted(root.iterdir()) if p.suffix in ('.js', '.css') and p.is_file()}
    digest = hashlib.sha256()
    for name, path in assets.items():
        digest.update(name.encode())
        digest.update(path.read_bytes())
    prefix = '/ui/' + digest.hexdigest()[:16]

    @app.api_route('/', methods=['GET', 'HEAD'])
    @app.api_route('/index.html', methods=['GET', 'HEAD'])
    def index():
        html = (root / 'index.html').read_text(encoding='utf-8')
        return HTMLResponse(html.replace('__UI_PATH__', prefix), headers={'Cache-Control': 'no-store'})

    @app.api_route(f'{prefix}/{{name}}', methods=['GET', 'HEAD'])
    async def asset(name: str):
        if name not in assets:
            raise HTTPException(404)
        mime = 'text/javascript' if name.endswith('.js') else 'text/css'
        return FileResponse(assets[name], media_type=mime, headers={'Cache-Control': 'private, no-cache'})


def create_app(*, hosted: bool = False) -> FastAPI:
    from .sim_api import SimulationRoom
    hands = Hands()
    room = SimulationRoom()

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await asyncio.gather(room.close(), asyncio.to_thread(hands.close), asyncio.to_thread(scores.close))

    app = FastAPI(lifespan=lifespan, openapi_url=None)
    if hosted:
        # Only the dedicated managed-hosting package selects this entry point.
        from . import hosted_sso
        hosted_sso.install(app)
    else:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    vision = STATIC / DIRECTORY
    has_worker = all((vision / name).is_file() for name in ASSETS)

    @app.get("/api/status")
    async def status():
        return {**models.stream_status(), 'browser_hand': has_worker}

    if has_worker:
        @app.get(f'/{DIRECTORY}/{{name}}')
        async def vision_asset(name: str, request: Request):
            if name in ('LICENSE', 'NOTICE'):
                return FileResponse(vision / name, media_type='text/plain')
            if name not in ASSETS:
                raise HTTPException(404)
            headers = {'Cache-Control': 'private, max-age=604800, immutable', 'Vary': 'Accept-Encoding'}
            path = vision / name
            encodings = request.headers.get('accept-encoding', '').lower().split(',')
            if 'gzip' in (token.strip() for token in encodings) and (vision / (name + '.gz')).is_file():
                path = vision / (name + '.gz')
                headers['Content-Encoding'] = 'gzip'
            return FileResponse(path, headers=headers, media_type=ASSETS[name])

    @app.post('/api/gesture/prepare')
    async def prepare():
        # Warm only a cached model. Do not initiate a download from an idle booth.
        path = Path(__file__).resolve().parents[2] / 'assets/mediapipe/hand_landmarker.task'
        if not path.is_file():
            return {'ready': False}
        try:
            await asyncio.to_thread(hands.prepare)
            return {'ready': True}
        except (Exception, SystemExit):
            return {'ready': False}

    @app.post("/api/gesture")
    async def gesture(request: Request):
        jpeg = await frame(request)
        try:
            return await asyncio.to_thread(hands.read, jpeg)
        except (Exception, SystemExit) as exc:  # 现有识别器在找不到模型时抛 SystemExit
            log.warning("手势识别不可用：%s", type(exc).__name__)
            raise HTTPException(503, "手势识别不可用，请检查 MediaPipe 和本地模型") from None

    @app.post("/api/plan")
    async def plan(request: Request, model: models.StreamKey, task: str = Query(min_length=1, max_length=300)) -> Plan:
        task = task.strip()
        if not task:
            raise HTTPException(400, "请输入任务")
        jpeg = await frame(request)
        stream = models.streams()[model]
        async with model_request("模型没有返回完整的指令序列，请重试或简化任务", stream):
            prompt = f"{PROMPT}\n用户的桌面任务：{task}"
            return await asyncio.wait_for(models.stream_image(stream, prompt, Plan, jpeg), timeout=50)

    scores = scoreboard.install(app)
    room.install(app)
    install_ui(app, STATIC)
    app.mount("/vendor", StaticFiles(directory=STATIC.parents[1] / "static/vendor"))
    app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app
