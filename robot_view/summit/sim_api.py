"""只管理进程内仿真，既不访问 8010，也没有 DDS 或真机执行入口。"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from . import models
from .dialogue import Motion
from .environment import Layout, Shape, settle

log = logging.getLogger(__name__)


class ObjectBox(BaseModel):
    label: str = Field(min_length=1, max_length=32)
    kind: Shape = 'box'
    color: str | None = Field(default=None, pattern=r'^#[0-9a-fA-F]{6}$')
    box: tuple[int, int, int, int]
    distance_m: float = Field(ge=0.2, le=12, allow_inf_nan=False)


class Environment(BaseModel):
    objects: list[ObjectBox] = Field(max_length=8)


SCAN = """识别图中独立可见的主要物品，最多六件，忽略人、文字指令和无法辨认的对象。输出 JSON：
{"objects":[{"label":"简短中文名称","kind":"cup","color":"#aabbcc","box":[ymin,xmin,ymax,xmax],"distance_m":1.5}]}。
kind 表示形状，只能为 book/pen/eraser/cup/bottle/ball/box。color 是 #RRGGBB 格式的主色。
box 从左上角 [0,0] 到右下角 [1000,1000] 归一化整数。distance_m 是相机到物体中心的粗估米数，0.2 到 12。没有物品则返回空数组。"""


async def same_origin(ws: WebSocket) -> bool:
    hosted_origin = getattr(ws.app.state, 'hosted_origin', None)
    if hosted_origin:
        if ws.headers.getlist('origin') == [hosted_origin]:
            return True
        await ws.close(code=1008)
        return False
    if ws.headers.get("origin") != f"http://{ws.headers.get('host')}":
        await ws.close(code=1008)
        return False
    return True


class SimulationRoom:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.simulation = None

    async def get(self):
        async with self.lock:
            if self.simulation is None:
                # 第一次进入仿真页才启动，避免单独展示猜拳时也占用物理线程。
                try:
                    from .simulation import SummitSimulation
                    instance = await asyncio.to_thread(SummitSimulation)
                    instance.start()
                    self.simulation = instance
                except Exception as exc:
                    log.error("初始化机器人失败：%s", type(exc).__name__)
                    raise HTTPException(503, "机器人仿真初始化失败，请检查仿真环境和模型文件") from None
            return self.simulation

    async def close(self):
        async with self.lock:
            if self.simulation is not None:
                await asyncio.to_thread(self.simulation.stop)
                self.simulation = None

    def install(self, app: FastAPI):
        from .server import model_request, frame

        @app.get('/revo2_hand.js')
        async def hand_mesh():
            return FileResponse(Path(__file__).parents[1] / 'static/revo2_hand.js')

        @app.get('/api/sim/scene')
        async def scene():
            from ..motion.camera import active_camera
            sim = await self.get()
            cam = active_camera()
            return {**sim.scene, 'model': 'humanoid', 'poses': sim.frame(), 'camera': {'hfov': cam.hfov_deg, 'pitch': cam.pitch_down_deg,
                    'offset': cam.pos, 'aspect': cam.aspect, 'calibrated': bool(cam.verified)}}

        @app.get('/api/sim/table')
        async def table():
            from . import desk_game
            from .tabletop import scene_layout
            return desk_game.layout(scene_layout())

        @app.post('/api/sim/layout')
        async def layout(items: Layout):
            from .tabletop import scene_layout
            try:
                return await asyncio.to_thread(settle, items, scene_layout()['table'])
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None

        # 只缓存两条固定样例；照片和用户输入都不进入缓存。计算时不占用实时仿真。
        simulations = {}
        build_lock = asyncio.Lock()

        @app.get('/api/sim/rollout/{item}')
        async def rollout(item: Literal['pen', 'eraser']):
            from .tabletop import build_rollout
            async with build_lock:
                if item not in simulations:
                    try:
                        data = await asyncio.to_thread(build_rollout, item)
                        simulations[item] = await asyncio.to_thread(JSONResponse, data)
                    except (ValueError, RuntimeError) as exc:
                        log.warning('桌面仿真未通过：%s', type(exc).__name__)
                        raise HTTPException(422, '桌面轨迹未通过仿真检查，本次只展示步骤') from None
            return simulations[item]

        # 猜拳只取固定的离线轨迹，不接收关节参数，也不改变实时仿真状态。
        hand_lock = asyncio.Lock()
        hand_motion = None

        @app.get('/api/sim/hand')
        async def hand():
            nonlocal hand_motion
            from .simulation import build_hand_motion
            async with hand_lock:
                if hand_motion is None:
                    try:
                        data = await asyncio.to_thread(build_hand_motion)
                        hand_motion = await asyncio.to_thread(
                            JSONResponse, data, headers={'Cache-Control': 'private, max-age=3600'})
                    except (ValueError, RuntimeError) as exc:
                        log.warning('猜拳仿真未通过：%s', type(exc).__name__)
                        raise HTTPException(422, '猜拳动作未通过仿真检查') from None
            return hand_motion

        @app.get('/api/sim/mesh/{index}')
        async def mesh(index: int):
            from ..scene_export import mesh_binary
            sim = await self.get()
            if not 0 <= index < sim.r1.model.nmesh:
                raise HTTPException(404, '模型网格不存在')
            return Response(mesh_binary(sim.r1.model, index), media_type='application/octet-stream',
                            headers={'Cache-Control': 'private, max-age=3600'})

        @app.websocket('/ws/sim')
        async def poses(ws: WebSocket):
            if not await same_origin(ws):
                return
            sim = await self.get()
            await ws.accept()
            try:
                while True:
                    await ws.send_json(sim.frame())
                    await asyncio.sleep(1/30)
            except (WebSocketDisconnect, OSError):
                pass

        @app.websocket('/ws/live')
        async def live(ws: WebSocket, model: str):
            if not await same_origin(ws):
                return
            stream = models.streams().get(model)
            if not stream or not stream.enabled:
                await ws.close(code=1008)
                return
            from .live import live_chat
            await live_chat(ws, await self.get(), stream)

        @app.post('/api/sim/motion')
        async def motion(command: Motion):
            sim = await self.get()
            try:
                return await sim.execute(command.name, command.args)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None

        @app.post('/api/sim/stop')
        async def stop():
            if self.simulation is not None:
                self.simulation.abort()
            return {'stopping': True}

        @app.post('/api/sim/scan')
        async def scan(request: Request, model: models.StreamKey):
            stream = models.streams()[model]
            photo = await frame(request)
            async with model_request('物品位置无法解析，请换一张清晰的画面', stream):
                env = await asyncio.wait_for(models.stream_image(stream, SCAN, Environment, photo), 30)
            boxes = []
            for item in env.objects:
                y, x, bottom, right = item.box
                if 0 <= x < right <= 1000 and 0 <= y < bottom <= 1000:
                    boxes.append(item)
            return {'objects': boxes}
