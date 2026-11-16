"""
把加载好的 MuJoCo 模型翻译成浏览器能画的东西：有哪些 body、每个 body 上挂了哪些几何体（形状 / 颜色 / 相对 body 的偏移）、
网格的三角形，以及此刻每个 body 在世界里的位姿。

浏览器不认识 MJCF，也不会做运动学，所以分工是：

    Python（MuJoCo）                                              浏览器（three.js）
    ────────────────────────────────────                          ──────────────────────────────
    MjModel ── export_scene() ──▶ /api/scene（JSON）  ──启动时一次──▶ 每个 body 建一个 Group，
                                                                   几何体按偏移挂进对应的 Group
    MjModel ── mesh_binary(i) ──▶ /api/mesh/<i>（二进制）─一次────▶ 网格的顶点 + 三角形
    MjData  ── body_poses()  ──▶ 每个 body 的世界位姿（xpos/xquat）─▶ 只挪 Group，不算关节

所以浏览器端永远只需要"每个 body 在哪、朝哪"，关节角怎么变成位姿全由 MuJoCo 算（mj_forward / mj_step）。

几何体分两类，靠 MJCF 里的 group 区分：R1_sim.xml 里 group=1 的是显示用网格（contype=0，不参与碰撞），
其余是碰撞体（有的是同一个网格再挂一次，有的是脚底的盒子和球）。浏览器默认只画显示用的，加上挂在 world 上的地板。

网格二进制格式（小端）：
    "MJM1"(4) nvert(u32) nface(u32) idx_bytes(u8) pad(3) + float32 顶点[nvert*3] + (uint16|uint32) 三角形[nface*3]
比 JSON 小得多，浏览器可以直接把字节当 Float32Array / Uint16Array 用。
"""
from __future__ import annotations

import struct

import mujoco
import numpy as np

GEOM_TYPE_NAMES = {
    int(mujoco.mjtGeom.mjGEOM_PLANE): "plane",
    int(mujoco.mjtGeom.mjGEOM_SPHERE): "sphere",
    int(mujoco.mjtGeom.mjGEOM_CAPSULE): "capsule",
    int(mujoco.mjtGeom.mjGEOM_ELLIPSOID): "ellipsoid",
    int(mujoco.mjtGeom.mjGEOM_CYLINDER): "cylinder",
    int(mujoco.mjtGeom.mjGEOM_BOX): "box",
    int(mujoco.mjtGeom.mjGEOM_MESH): "mesh",
}

MESH_MAGIC = b"MJM1"


def _name(model: mujoco.MjModel, objtype: mujoco.mjtObj, i: int) -> str:
    return mujoco.mj_id2name(model, objtype, i) or ""


def export_scene(model: mujoco.MjModel) -> dict:
    """模型里一切不随时间变的、画图要用的东西。启动时算一次，之后每个浏览器来要都给同一份。"""
    bodies = [
        {"id": b, "name": _name(model, mujoco.mjtObj.mjOBJ_BODY, b), "parent": int(model.body_parentid[b])}
        for b in range(model.nbody)
    ]

    geoms = []
    for g in range(model.ngeom):
        gtype = int(model.geom_type[g])
        geoms.append({
            "id": g,
            "body": int(model.geom_bodyid[g]),                       # 挂在哪个 body 上（0 = world，比如地板）
            "type": GEOM_TYPE_NAMES.get(gtype, "unknown"),
            "size": model.geom_size[g].tolist(),                     # 含义随 type 变：盒子是半长宽高，球是半径……
            "pos": model.geom_pos[g].tolist(),                       # 相对所在 body 的偏移
            "quat": model.geom_quat[g].tolist(),                     # 相对所在 body 的朝向，MuJoCo 顺序 w, x, y, z
            "rgba": model.geom_rgba[g].tolist(),
            "group": int(model.geom_group[g]),                       # R1_sim.xml：1 = 显示用网格，0 = 碰撞体
            "mesh": int(model.geom_dataid[g]) if gtype == mujoco.mjtGeom.mjGEOM_MESH else -1,
        })

    meshes = [
        {"id": i, "name": _name(model, mujoco.mjtObj.mjOBJ_MESH, i), "nvert": int(model.mesh_vertnum[i])}
        for i in range(model.nmesh)
    ]

    # model.names 是所有名字用 \0 连起来的字节串，第一个就是 <mujoco model="..."> 里的模型名
    model_name = model.names[: model.names.find(b"\x00")].decode() if model.names else "mujoco"
    return {
        "model": model_name,
        "nbody": model.nbody,
        "bodies": bodies,
        "geoms": geoms,
        "meshes": meshes,
    }


def body_poses(data: mujoco.MjData) -> dict:
    """
    此刻每个 body 在世界里的位姿，直接取 MjData.xpos / xquat。
    调用前必须先 mj_forward（或 mj_step），否则拿到的是上一次算的结果。
    """
    return {
        "xpos": np.round(data.xpos, 6).ravel().tolist(),     # nbody × 3：x, y, z（米）
        "xquat": np.round(data.xquat, 6).ravel().tolist(),   # nbody × 4：w, x, y, z
    }


def mesh_binary(model: mujoco.MjModel, mesh_id: int) -> bytes:
    """第 mesh_id 个网格的顶点和三角形，打成上面 docstring 里说的二进制格式。"""
    va, vn = int(model.mesh_vertadr[mesh_id]), int(model.mesh_vertnum[mesh_id])
    fa, fn = int(model.mesh_faceadr[mesh_id]), int(model.mesh_facenum[mesh_id])
    verts = np.ascontiguousarray(model.mesh_vert[va: va + vn], dtype=np.float32)
    # 三角形里存的是顶点序号；顶点不超过 65535 个时用 uint16，体积减半
    idx_bytes = 2 if vn <= 0xFFFF else 4
    faces = np.ascontiguousarray(model.mesh_face[fa: fa + fn], dtype=np.uint16 if idx_bytes == 2 else np.uint32)
    header = MESH_MAGIC + struct.pack("<IIBxxx", vn, fn, idx_bytes)
    return header + verts.tobytes() + faces.tobytes()
