"""
R1 的 MuJoCo 模型 + 电机槽位表。后面每一步读写关节角都走这张表。

真机按"槽位"给电机编号（LowState_.motor_state 是 35 个槽位的定长数组），MuJoCo 把关节角存在 qpos 数组里，
两边的顺序不一样。R1_sim.xml 里第 i 个执行器对应槽位 i，所以对应关系可以从模型里一路查出来：

    真机                          MuJoCo 模型（assets/r1/scene_sim.xml → R1_sim.xml）
    ──────────────────────        ──────────────────────────────────────────────────────────────────
    motor_state[i]  ══ 槽位 i ══  第 i 个执行器 ─ actuator_trnid[i, 0] ─▶ 关节 ─ jnt_qposadr ─▶ qpos 地址

    槽位 13  waist_yaw            ─▶ waist_yaw_joint            ─▶ qpos[20]
    槽位 15  left_shoulder_pitch  ─▶ left_shoulder_pitch_joint  ─▶ qpos[23]
    槽位 29  head_pitch           ─▶ head_pitch_joint           ─▶ qpos[21]

为什么要查表而不是手写地址：qpos 按 body 树的深度优先顺序排（浮动基座 7 个数 → 左腿 → 右腿 → 腰 → 头 → 左臂
→ 右臂 → 占位关节），槽位的顺序是 腿 → 腰 → 左臂 → 右臂 → 头，中间还夹着占位。两个顺序对不上，
而且 qpos 的顺序会随模型里 body 的摆放而变。

模型占用的 31 个槽位分两种，另有 4 个不在模型里：
    真实关节 26 个   槽位 0–13、15–19、22–26、29、30（config.REAL_JOINT_SLOTS）
    占位关节  5 个   槽位 14、20、21、27、28：腰俯仰、左/右腕的俯仰和偏航。R1 没有这几个电机，
                     模型为了让执行器序号和槽位对齐，各放了一个挂在 world 下面、没有几何体的空关节。
                     识别方法：关节所在 body 的父亲是 world，且 body 上没有任何 geom
    不在模型里 4 个  槽位 31–34，只存在于真机消息里
按槽位读写关节角时只碰 26 个真实关节：占位槽位和 31–34 读出来是 0，写进去的值被忽略。

加载时的检查（不满足就抛 ModelLayoutError，不带着一张错位的表往下跑）：
    1. 执行器正好 31 个
    2. 26 个真实槽位都落在非占位关节上，其余 5 个都是占位关节
    3. 抽查名字：槽位 15 / 29 / 30 的执行器是 left_shoulder_pitch / head_pitch / head_yaw

用法:
    r1 = load_r1()                               # 加载 + 建表 + 检查
    data = mujoco.MjData(r1.model)
    r1.write_joint_angles(data, q_by_slot)       # q_by_slot[i] = 槽位 i 的角度（弧度），长度 35
    mujoco.mj_forward(r1.model, data)            # 写 qpos 不会自动更新各 body 的位姿，要调用方自己算
    q = r1.read_joint_angles(data)               # 长度 35，下标就是槽位
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import mujoco
import numpy as np

from . import config


class ModelLayoutError(RuntimeError):
    """模型的执行器 / 关节布局和真机槽位对不上。"""


@dataclass(frozen=True)
class Slot:
    """槽位表的一行：槽位 → 执行器 → 关节 → qpos 地址。"""

    slot: int                                    # 槽位号 = 执行器序号 = LowState_.motor_state 的下标
    actuator: str                                # 执行器名，如 left_shoulder_pitch
    joint: str                                   # 它驱动的关节名，如 left_shoulder_pitch_joint
    joint_id: int                                # 关节 id（actuator_trnid[slot, 0]）
    qpos_adr: int                                # 关节角在 MjData.qpos 里的下标（jnt_qposadr[joint_id]）
    joint_range: Optional[tuple[float, float]]   # 关节范围（弧度）；None = 模型里没设限位（占位关节）
    placeholder: bool                            # True = 占位关节，按槽位读写关节角时跳过


def build_slot_table(model: mujoco.MjModel) -> tuple[Slot, ...]:
    """
    从模型里查出每个执行器（= 槽位）驱动哪个关节、关节角存在 qpos 的哪个下标。

    只建表，不核对槽位布局（那是 check_slot_layout 的事），所以布局不对时也能把表打出来看。
    """
    slots: list[Slot] = []
    for i in range(model.nu):
        actuator = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_ACTUATOR, i) or ""
        # 执行器 → 关节。actuator_trnid[i, 0] 只有在传动类型是"关节"时才是关节 id（否则是肌腱 / site 的 id）
        if model.actuator_trntype[i] != mujoco.mjtTrn.mjTRN_JOINT:
            raise ModelLayoutError(f"执行器 {i}（{actuator}）驱动的不是关节，没法对应到 qpos")
        jid = int(model.actuator_trnid[i, 0])
        joint = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_JOINT, jid) or ""
        # 关节 → qpos。只有单自由度的转动关节，在 qpos 里才正好是一个角度
        if model.jnt_type[jid] != mujoco.mjtJoint.mjJNT_HINGE:
            raise ModelLayoutError(f"执行器 {i}（{actuator}）驱动的关节 {joint} 不是转动关节，qpos 里不是一个角度")
        body = int(model.jnt_bodyid[jid])
        slots.append(Slot(
            slot=i,
            actuator=actuator,
            joint=joint,
            joint_id=jid,
            qpos_adr=int(model.jnt_qposadr[jid]),
            joint_range=(float(model.jnt_range[jid, 0]), float(model.jnt_range[jid, 1])) if model.jnt_limited[jid] else None,
            # 占位关节：所在 body 直接挂在 world（body 0）下面，并且没有任何几何体
            placeholder=bool(model.body_parentid[body] == 0 and model.body_geomnum[body] == 0),
        ))
    if len({s.joint_id for s in slots}) != len(slots):
        raise ModelLayoutError("有两个执行器驱动同一个关节，槽位和 qpos 地址不是一一对应")
    return tuple(slots)


def check_slot_layout(slots: tuple[Slot, ...]) -> list[str]:
    """核对槽位表和真机的槽位布局（config 里的事实），返回所有对不上的地方；空列表 = 全部对得上。"""
    problems: list[str] = []
    # 1. 执行器个数（槽位表一个执行器一行）
    if len(slots) != config.NUM_ACTUATORS:
        problems.append(f"执行器应该正好 {config.NUM_ACTUATORS} 个，模型里有 {len(slots)} 个")
    # 2. 模型里非占位的槽位应该恰好是那 26 个真实槽位；两边一致，剩下的 5 个也就都是占位
    real = {s.slot for s in slots if not s.placeholder}
    expected = set(config.REAL_JOINT_SLOTS)
    if expected - real:
        problems.append(f"槽位 {sorted(expected - real)} 应该是真实关节，模型里却是占位关节或没有这个槽位")
    if real - expected:
        problems.append(f"槽位 {sorted(real - expected)} 应该是占位关节，模型里却不是")
    # 3. 抽查名字
    for slot, name in config.SLOT_NAME_SPOT_CHECKS.items():
        if slot >= len(slots):
            problems.append(f"槽位 {slot} 的执行器应该是 {name}，模型里没有这个槽位")
        elif slots[slot].actuator != name:
            problems.append(f"槽位 {slot} 的执行器应该是 {name}，模型里是 {slots[slot].actuator}")
    return problems


class R1Model:
    """MuJoCo 模型 + 槽位表，以及按槽位读写关节角的两个小工具。用 load_r1() 创建。"""

    def __init__(self, model: mujoco.MjModel, slots: tuple[Slot, ...]):
        self.model = model
        self.slots = slots   # 下标就是槽位号，共 31 行
        # 读写只碰真实关节：先把它们的槽位号和 qpos 下标各排成一个数组，读写时一次索引完成
        real = [s for s in slots if not s.placeholder]
        self._real_slots = np.array([s.slot for s in real], dtype=int)
        self._real_qpos_adr = np.array([s.qpos_adr for s in real], dtype=int)

    def read_joint_angles(self, data: mujoco.MjData) -> np.ndarray:
        """
        按槽位读关节角（弧度）。返回长度 35 的数组，下标就是槽位号，和 LowState_.motor_state 对齐；
        占位槽位和模型里没有的 31–34 恒为 0。
        """
        q = np.zeros(config.NUM_MOTOR_SLOTS)
        q[self._real_slots] = data.qpos[self._real_qpos_adr]
        return q

    def write_joint_angles(self, data: mujoco.MjData, q_by_slot) -> None:
        """
        按槽位写关节角（弧度）。q_by_slot 长度 35，q_by_slot[i] 是槽位 i 的角度（真机 35 个 motor_state 的 q
        按顺序排好就能直接传）；占位槽位和 31–34 的值被忽略。

        只改 data.qpos，而且原样写入：不按关节范围截断（真机报多少就显示多少），也不做运动学——
        写完要调用方自己 mujoco.mj_forward / mj_kinematics，各 body 的位姿才会更新。
        """
        q = np.asarray(q_by_slot, dtype=float)
        if q.shape != (config.NUM_MOTOR_SLOTS,):
            raise ValueError(f"q_by_slot 应该是 {config.NUM_MOTOR_SLOTS} 个数（每个槽位一个），收到的形状是 {q.shape}")
        data.qpos[self._real_qpos_adr] = q[self._real_slots]


def load_r1(scene_xml: Path | str = config.SCENE_XML) -> R1Model:
    """加载场景文件 → 建槽位表 → 核对布局。布局对不上抛 ModelLayoutError。"""
    path = Path(scene_xml)
    if not path.is_file():
        raise FileNotFoundError(f"找不到模型文件 {path}；assets/r1/ 下应有 scene_sim.xml、R1_sim.xml 和 meshes/")
    model = mujoco.MjModel.from_xml_path(str(path))
    slots = build_slot_table(model)
    problems = check_slot_layout(slots)
    if problems:
        raise ModelLayoutError(f"{path.name} 的槽位布局和真机对不上：\n  - " + "\n  - ".join(problems))
    return R1Model(model, slots)
