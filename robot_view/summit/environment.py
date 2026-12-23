"""将俯拍图上的物体映射到一个有物理支撑的参考桌面。不是深度重建。"""
from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

Pixel = Annotated[int, Field(ge=0, le=1000)]
Shape = Literal['book', 'pen', 'eraser', 'cup', 'bottle', 'ball', 'box']


class Observation(BaseModel):
    label: str = Field(min_length=1, max_length=40)
    kind: Shape = 'box'
    box: tuple[Pixel, Pixel, Pixel, Pixel]
    color: str | None = Field(default=None, pattern=r'^#[0-9a-fA-F]{6}$')

    @model_validator(mode='after')
    def positive_box(self):
        top, left, bottom, right = self.box
        if bottom <= top or right <= left:
            raise ValueError('无效的物体框')
        return self


class Layout(BaseModel):
    items: list[Observation] = Field(max_length=8)


def _dimensions(kind, width, depth):
    long = max(width, depth)
    if kind == 'pen':
        return [min(.19, max(.10, long)), .016, .016]
    if kind == 'book':
        length = min(.25, max(long, .14))
        return [length, length*.71, .021]
    if kind == 'eraser':
        return [.062, .035, .024]
    if kind in ('ball', 'bottle', 'cup'):
        d = min(.10, max(min(width, depth), .055))
        return [d, d, d * {'ball':1, 'cup':1.15, 'bottle':2.5}[kind]]
    return [min(.18, max(.035, depth)), min(.2, max(.035, width)), .055]


def settle(layout: Layout, table: dict) -> dict:
    """按图片相对方位放置简化碰撞体，模拟落桌。保留重叠提示，不强求固定的堆叠关系。"""
    import mujoco
    import numpy as np

    x, y, z = table['pos']
    length, width, thickness = table['size']
    support = z + thickness / 2
    spec = mujoco.MjSpec()
    spec.worldbody.add_geom(name='desk', type=mujoco.mjtGeom.mjGEOM_BOX, pos=[x,y,z],
                            size=[s / 2 for s in table['size']])
    objects, heights = [], []
    for i, item in enumerate(layout.items):
        top, left, bottom, right = item.box
        u, v = (left + right)/2000, (top + bottom)/2000
        a, b, c = size = _dimensions(item.kind, (right-left)*width/1000, (bottom-top)*length/1000)
        px = x + (.5-v) * (length-a-.008)
        py = y + (.5-u) * (width-b-.008)
        base = max([support] + [h for ox,oy,dx,dy,h in heights if abs(px-ox) < (dx+a)/2 and abs(py-oy) < (dy+b)/2])
        heights.append((px, py, a, b, base+c+.003))
        key = f'prop_{i}'
        body = spec.worldbody.add_body(name=key, pos=[px, py, base+c/2+.003])
        body.add_freejoint()
        # 用保守的长方体近似细长、扁平物体；圆柱类和球体使用对应碰撞形状。
        geom, half = mujoco.mjtGeom.mjGEOM_BOX, [a/2, b/2, c/2]
        if item.kind in ('cup', 'bottle'):
            geom, half = mujoco.mjtGeom.mjGEOM_CYLINDER, [a/2, c/2, 0]
        if item.kind == 'ball':
            geom, half = mujoco.mjtGeom.mjGEOM_SPHERE, [a/2, 0, 0]
        body.add_geom(name=f'{key}_geom', type=geom, size=half, mass=max(.01, a*b*c*400),
                      friction=[.8,.005,.001], solref=[.008, 1])
        objects.append(dict(id=key, kind=item.kind, label=item.label, color=item.color, size=size,
                            point=[round(v*1000),round(u*1000)]))
    m = spec.compile()
    d = mujoco.MjData(m)
    mujoco.mj_step(m, d, nstep=round(1.2/m.opt.timestep))
    poses = {}
    for obj in objects:
        key = obj['id']
        pos = d.body(key).xpos
        if pos[2] < support-.002 or abs(pos[0]-x) > length/2 or abs(pos[1]-y) > width/2:
            raise ValueError('有物体滑出桌面，请检查重叠标注或重新拍摄')
        poses[key] = [*pos.tolist(), *d.body(key).xquat.tolist()]
    if not np.isfinite(d.qpos).all() or not math.isfinite(d.time) or np.linalg.norm(d.qvel) > .1:
        raise ValueError('物体未稳定，请分开摆放后重试')
    return dict(table=table, objects=objects, poses=poses)
