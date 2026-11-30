"""检查动作下发整条链路：tool → 规划 → 存盘 → 审核开关 → 发送 → 仿真执行。离线，不开网页，不连机器人，七步：
  0) Tool 层：注册表、给 LLM 的函数声明、参数校验（缺必填 / 未知参数 / 不是数字 / 超范围截断或拒绝）
  1) 规划 look：帧数、只有头在动、速度不超限、软限位截断和参数校验
  1b) 通用轨迹层（多段）：段与段首尾相接、没提到的关节保持不动、每个关节按自己的限速延长、软限位截断、非法段报错
  1c) 调试动作 jog_joint 与自碰撞检查：只动选中的关节、相对实测角度、截到软限位；会碰到身体的计划被拒绝
      （站姿下右肩 roll +10° 手碰大腿）、反方向可以；单段动作不用查中止路径、多段要查，且能查出"只有中途中止才会碰"的情况；
      发给真机的 ActionManager 必须带自碰撞检查
  1d) point_right（不给 LLM，审核页面用）：只动右臂 4 个关节、独立正运动学验证指向误差、超范围截断、指不到时拒绝、方向网格全部可达
  1e) point_at：已知点投影到画面再交回 point_at 能还原、手指向从右肩看过去的方向；左边 / 太近的物体被拒绝；
      头转过之后方向跟着变；.env 的 MAC_CAMERA_HFOV / ASPECT / PITCH_DOWN 生效，没设时带\"没标定\"警告
  2) 报文格式：每帧是完整的 unitree_hg LowCmd_（5 个字段、35 个 MotorCmd_ × 7 个字段，照原项目的填法），
     数值是 float32 精确值；用 unitree_sdk2py 的 LowCmd_ 序列化再反序列化（不联网），和存的完全一样；
     符合官方"接管 / 释放"要求：第一帧 q = 实测 + 增益 + 权重 1 在同一条消息里；权重只能逐级下降、release 1 s 线性到 0
  3) 存盘、审核与发送：审核开时生成后一帧都不发；确认后发出的消息 = 计划文件 = 发送记录；拒绝 / 审核关；
     文件被改过、机器人姿势变了时拒绝发送；中止时改发 1 s 平滑释放，最后一条权重 0；孪生模式（deliver=None）只存不发；发送记录每行带实测关节角，发完算出跟踪误差
  4) 在仿真里执行：头跟上目标、release 后回正，身体不晃、手臂和腿不受影响
  4b) 经 ActionManager 发给仿真：发送记录里有实测关节角、跟踪误差合理
  4c) point_right 在仿真里执行：停稳后实测姿态的手指向目标方向，身体不晃
  5) 接收端超时：报文中断后，权重自己降到 0
  6) voice_chat 侧：只转发声明过的动作（调试动作 jog_joint 不在声明里，LLM 编出这个名字也不转发）；point_at 存标点调试图
用法: .venv/bin/python -m checks.check_actions（在仓库根目录）
全部通过时最后一行是"✅ 全部通过"，退出码 0；否则对应那条打 ❌，退出码 1。
"""
import json
import math
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

from robot_view.execution.manager import ActionError, ActionManager
from robot_view.motion import config as c
from robot_view.motion.arm_sdk import NUM_MOTOR_CMD
from robot_view.motion.collision import SelfCollisionChecker
from robot_view.motion.joints import ARM_SDK_SLOTS, BY_NAME, BY_SLOT, HEAD_PITCH, HEAD_SPEED, HEAD_YAW, JOINTS
from robot_view.motion.planner import Segment, plan_motion
from robot_view.tools import TOOLS, plan_tool, tool_declarations, tool_ui
from robot_view.model import load_r1
from robot_view.sim import config as sim_c
from robot_view.sim.simulator import Simulator

failed = 0


def check(desc: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  {'✅' if ok else '❌'} {desc}" + (f"  —— {detail}" if detail else ""))


def tilt_deg(qpos) -> float:
    x, y = qpos[4], qpos[5]
    return math.degrees(math.acos(max(-1.0, min(1.0, 1 - 2 * (x * x + y * y)))))


def q_of(f: dict, slot: int) -> float:
    return f["msg"]["motor_cmd"][slot]["q"]


def read_jsonl(path: str) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]


def plan_look(q35, names, yaw_deg, pitch_deg, move_s=None, hold_s=None) -> dict:
    """look 计划：走和网页 / LLM 一样的 tool 入口（不给的时长用默认值）。q35 = 35 个槽位的实测关节角。"""
    params = {"yaw_deg": yaw_deg, "pitch_deg": pitch_deg, "move_s": move_s, "hold_s": hold_s}
    return plan_tool("look", {k: v for k, v in params.items() if v is not None}, q35, names)


def look(mgr: ActionManager, yaw_deg, pitch_deg, move_s=None, hold_s=None) -> dict:
    params = {"yaw_deg": yaw_deg, "pitch_deg": pitch_deg, "move_s": move_s, "hold_s": hold_s}
    return mgr.create_plan("look", {k: v for k, v in params.items() if v is not None})


def expect_error(desc: str, exc, fn) -> None:
    try:
        fn()
        check(desc, False, "没有报错")
    except exc as e:
        check(desc, True, str(e))


r1 = load_r1()
sim = Simulator(r1)
names = {s: r1.slots[s].actuator for s in ARM_SDK_SLOTS}
q0 = sim.joint_angles()
start = {s: float(q0[s]) for s in ARM_SDK_SLOTS}
others = [s for s in ARM_SDK_SLOTS if s not in (HEAD_PITCH, HEAD_YAW)]

# ------------------------------------------------------------------ 0
print("[0] Tool 层")
decl = {d["name"]: d for d in tool_declarations()}
check("注册表里有 look；给 LLM 的声明 = 注册表里 expose_to_llm 的 tool，表单描述 = 全部 tool",
      "look" in TOOLS and set(decl) == {n for n, t in TOOLS.items() if t.expose_to_llm} and {u["name"] for u in tool_ui()} == set(TOOLS))
ld = decl["look"]
props = ld["parameters"]["properties"]
check("look 的函数声明：4 个 number 参数，yaw/pitch 必填，范围 = 头部关节软限位",
      set(props) == {"yaw_deg", "pitch_deg", "move_s", "hold_s"} and ld["parameters"]["required"] == ["yaw_deg", "pitch_deg"]
      and all(v["type"] == "number" for v in props.values())
      and (props["yaw_deg"]["minimum"], props["yaw_deg"]["maximum"]) == BY_NAME["head_yaw"].limit_deg
      and (props["pitch_deg"]["minimum"], props["pitch_deg"]["maximum"]) == BY_NAME["head_pitch"].limit_deg,
      f"yaw {props['yaw_deg']['minimum']}～{props['yaw_deg']['maximum']}，pitch {props['pitch_deg']['minimum']}～{props['pitch_deg']['maximum']}")
check("函数声明只用 JSON Schema 通用字段（Gemini / OpenAI 都能直接用）",
      all(set(d) == {"name", "description", "parameters"}
          and all(set(v) <= {"type", "description", "minimum", "maximum", "enum"} for v in d["parameters"]["properties"].values())
          for d in decl.values()))
ui = {u["name"]: u for u in tool_ui()}
check("调试动作 jog_joint 不在给 LLM 的声明里，但在审核页面的表单里（标了 debug，排在 LLM 动作后面）",
      "jog_joint" in TOOLS and "jog_joint" not in decl and ui["jog_joint"]["debug"] is True and ui["look"]["debug"] is False
      and [u["name"] for u in tool_ui()].index("look") < [u["name"] for u in tool_ui()].index("jog_joint"))
jp = {p_["name"]: p_ for p_ in ui["jog_joint"]["params"]}
check("jog_joint 的 joint 是选项参数：13 个 arm_sdk 关节，每个都带\"模型里正方向\"的说明",
      jp["joint"]["kind"] == "choice" and jp["joint"]["choices"] == [j.name for j in JOINTS]
      and len(jp["joint"]["choice_hints"]) == 13 and all(h.startswith("模型里") for h in jp["joint"]["choice_hints"]))
jg = TOOLS["jog_joint"]
expect_error("选项参数取了不在列表里的值时拒绝", ValueError, lambda: jg.validate({"joint": "left_knee"}))
expect_error("jog 幅度超过 ±15° 时拒绝（不截断）", ValueError, lambda: jg.validate({"joint": "right_elbow", "delta_deg": 20}))
lk = TOOLS["look"]
expect_error("缺必填参数时拒绝", ValueError, lambda: lk.validate({"yaw_deg": 10}))
expect_error("有未知参数时拒绝", ValueError, lambda: lk.validate({"yaw_deg": 10, "pitch_deg": 0, "roll_deg": 5}))
expect_error("参数不是数字时拒绝", ValueError, lambda: lk.validate({"yaw_deg": "abc", "pitch_deg": 0}))
expect_error("时长超范围（reject）时拒绝", ValueError, lambda: lk.validate({"yaw_deg": 10, "pitch_deg": 0, "move_s": 0.05}))
v, w = lk.validate({"yaw_deg": "120", "pitch_deg": -50})
check("角度超范围（clamp）时截到范围并给出警告；字符串数字能识别；没给的时长用默认值",
      v == {"yaw_deg": 86.0, "pitch_deg": -31.5, "move_s": 1.5, "hold_s": 2.0} and len(w) == 2, "; ".join(w))
real = {j.slot: j for j in JOINTS}
check("关节表：13 个槽位 = 官方 arm_sdk 关节，名字 = 模型执行器名，软限位在模型硬限位以内（误差 0.05°，四舍五入）",
      tuple(sorted(real)) == tuple(sorted(ARM_SDK_SLOTS)) and len(JOINTS) == 13
      and all(r1.slots[j.slot].actuator == j.name for j in JOINTS)
      and all(math.degrees(r1.slots[j.slot].joint_range[0]) - 0.05 <= j.limit_deg[0] < j.limit_deg[1]
              <= math.degrees(r1.slots[j.slot].joint_range[1]) + 0.05 for j in JOINTS))

# ------------------------------------------------------------------ 1
print("\n[1] 规划 look(yaw=+30°, pitch=−20°, move 1.5 s, hold 2 s)")
p = plan_look(q0, names, 30, -20, 1.5, 2.0)
fr = p["frames"]
expect_n = 1 + round(1.5 * c.FRAME_HZ) + round(2.0 * c.FRAME_HZ) + round(c.RELEASE_S * c.FRAME_HZ)
check("帧数 = 1 enable + move + hold + release", p["n_frames"] == len(fr) == expect_n, f"{len(fr)} 帧")
move_end = [f for f in fr if f["phase"] == "move"][-1]
check("move 最后一帧到达目标（俯仰 −20°、偏航 +30°）",
      abs(math.degrees(q_of(move_end, 29)) + 20) < 1e-3 and abs(math.degrees(q_of(move_end, 30)) - 30) < 1e-3)
check("其余 11 个上半身关节每一帧都等于起始姿势",
      all(abs(q_of(f, s) - start[s]) < 1e-6 for f in fr for s in others))
speed = max(abs(math.degrees(q_of(b, k) - q_of(a, k))) * c.FRAME_HZ for a, b in zip(fr, fr[1:]) for k in (29, 30))
check(f"头的逐帧速度不超过 {HEAD_SPEED:.0f}°/s", speed <= HEAD_SPEED + 1e-3, f"最大 {speed:.1f}°/s")
p2 = plan_look(q0, names, 120, 50, 0.3, 0)
check("超出软限位被截断并给出警告",
      p2["effective"]["yaw_deg"] == BY_NAME["head_yaw"].limit_deg[1] and p2["effective"]["pitch_deg"] == BY_NAME["head_pitch"].limit_deg[1]
      and sum("超出范围" in w for w in p2["warnings"]) == 2, "; ".join(p2["warnings"][:2]))
check("转得太快时 move_s 被自动延长并给出警告",
      p2["effective"]["move_s"] > 0.3 and any("延长" in w for w in p2["warnings"]), f"move_s → {p2['effective']['move_s']} s")
check("计划里记录了动作段：1 段，目标 = 生效的 yaw / pitch，帧范围覆盖 move + hold",
      len(p["segments"]) == 1 and p["segments"][0]["targets_deg"] == {"head_pitch": -20.0, "head_yaw": 30.0}
      and p["segments"][0]["frames"] == [1, len(fr) - round(c.RELEASE_S * c.FRAME_HZ) - 1])
expect_error("没有这个 tool 时报 KeyError", KeyError, lambda: plan_tool("fly", {}, q0, names))

# ------------------------------------------------------------------ 1b
print("\n[1b] 通用轨迹层：左臂 当前 → A → B（两段）")
LA = ["left_shoulder_pitch", "left_shoulder_roll", "left_elbow"]
A = {"left_shoulder_pitch": math.radians(-30), "left_shoulder_roll": math.radians(20), "left_elbow": math.radians(60)}
B = {"left_shoulder_pitch": math.radians(-60), "left_elbow": math.radians(30)}            # roll 没提到 → 保持 A 的值
m = plan_motion(start, [Segment(A, 2.0, 0.5, "举到 A"), Segment(B, 1.0, 1.0, "举到 B")])
mf = m["frames"]
seg_a, seg_b = m["segments"]
end_a, end_b = mf[seg_a["frames"][1]], mf[seg_b["frames"][1]]
sl = {n: BY_NAME[n].slot for n in LA}
check("帧数 = 1 enable + (move + hold) × 2 + release",
      len(mf) == m["n_frames"] == 1 + 200 + 50 + 100 + 100 + round(c.RELEASE_S * c.FRAME_HZ), f"{len(mf)} 帧")
check("第 1 段结束到达 A，第 2 段结束到达 B，且 B 没提到的 roll 保持 A 的值",
      all(abs(q_of(end_a, sl[n]) - A[n]) < 1e-6 for n in A)
      and abs(q_of(end_b, sl["left_shoulder_pitch"]) - B["left_shoulder_pitch"]) < 1e-6
      and abs(q_of(end_b, sl["left_elbow"]) - B["left_elbow"]) < 1e-6
      and abs(q_of(end_b, sl["left_shoulder_roll"]) - A["left_shoulder_roll"]) < 1e-6)
check("第 2 段从第 1 段终点接着走（相邻帧没有跳变：每帧变化 ≤ 限速 / 100）",
      all(abs(math.degrees(q_of(b, s) - q_of(a, s))) * c.FRAME_HZ <= BY_SLOT[s].max_speed_deg_s + 1e-3
          for a, b in zip(mf, mf[1:]) for s in ARM_SDK_SLOTS))
moved = {sl[n] for n in LA}
check("段里没提到的 10 个关节（右臂、腰、头、左臂其余）每一帧都等于起始姿势",
      all(abs(q_of(f, s) - start[s]) < 1e-6 for f in mf for s in ARM_SDK_SLOTS if s not in moved))
check("release 期间关节目标停在 B，权重线性降到 0",
      all(q_of(f, s) == q_of(end_b, s) for f in mf[seg_b["frames"][1] + 1:] for s in ARM_SDK_SLOTS)
      and mf[-1]["msg"]["mode_pr"] == 0)
elbow0 = math.degrees(start[BY_NAME["left_elbow"].slot])
fast = plan_motion(start, [Segment({"left_elbow": math.radians(100.0)}, 0.5)])     # 100° 在软限位内
need = abs(100.0 - elbow0) / BY_NAME["left_elbow"].max_speed_deg_s
check(f"手臂按自己的限速（{BY_NAME['left_elbow'].max_speed_deg_s}°/s）延长 move_s，并给出警告",
      abs(fast["segments"][0]["move_s"] - round(round(need * c.FRAME_HZ) / c.FRAME_HZ, 4)) < 1e-9
      and any("left_elbow" in w and "延长" in w for w in fast["warnings"]), f"0.5 s → {fast['segments'][0]['move_s']} s")
over = plan_motion(start, [Segment({"left_elbow": math.radians(170)}, 5.0)])
check("超出关节软限位被截到限位并给出警告",
      abs(math.degrees(over["target_q"][str(BY_NAME["left_elbow"].slot)]) - BY_NAME["left_elbow"].limit_deg[1]) < 1e-3
      and any("软限位" in w for w in over["warnings"]), over["warnings"][0] if over["warnings"] else "")
expect_error("未知关节名时拒绝", ValueError, lambda: plan_motion(start, [Segment({"left_knee": 0.1}, 1.0)]))
expect_error("move_s ≤ 0 时拒绝", ValueError, lambda: plan_motion(start, [Segment({"head_yaw": 0.1}, 0.0)]))
expect_error("没有动作段时拒绝", ValueError, lambda: plan_motion(start, []))

# ------------------------------------------------------------------ 1c
print("\n[1c] 调试动作 jog_joint 与自碰撞检查（模型站姿：右手离右大腿约 3.9 cm）")
checker = SelfCollisionChecker(r1)
JS = {n: BY_NAME[n].slot for n in ("right_shoulder_pitch", "right_shoulder_roll", "head_pitch")}
pj = plan_tool("jog_joint", {"joint": "right_shoulder_pitch", "delta_deg": 10}, q0, names, checker)
moved_slots = {s for s in ARM_SDK_SLOTS if any(abs(q_of(f, s) - start[s]) > 1e-6 for f in pj["frames"])}
check("jog 只动选中的那个关节，目标 = 实测角度 + 10°，生效参数写明起止角度",
      moved_slots == {JS["right_shoulder_pitch"]} and abs(pj["effective"]["delta_deg"] - 10) < 1e-3
      and abs(pj["effective"]["from_deg"] - math.degrees(start[JS["right_shoulder_pitch"]])) < 0.01,
      f"{pj['effective']['from_deg']}° → {pj['effective']['to_deg']}°")
check("计划里带自碰撞检查报告：通过，每帧都有间隙值，单段动作不用查中止路径",
      pj["collision"]["ok"] and len(pj["collision"]["per_frame_cm"]) == pj["n_frames"]
      and pj["collision"]["abort_paths_checked"] == 0 and "单段直线" in pj["collision"]["abort_paths_note"],
      f"最小间隙 {pj['collision']['worst']['clearance_cm']} cm（{' ↔ '.join(pj['collision']['worst']['pair'])}）")
q_near = q0.copy()
q_near[JS["head_pitch"]] = math.radians(25)
pc = plan_tool("jog_joint", {"joint": "head_pitch", "delta_deg": 10}, q_near, names, checker)
check("jog 超出关节软限位时截到限位并给出警告", abs(pc["effective"]["to_deg"] - BY_NAME["head_pitch"].limit_deg[1]) < 1e-3
      and any("软限位" in w for w in pc["warnings"]), pc["warnings"][0] if pc["warnings"] else "")
try:
    plan_tool("jog_joint", {"joint": "right_shoulder_roll", "delta_deg": 10}, q0, names, checker)
    check("站姿下右肩 roll +10°（往里收）手会碰到大腿：计划被拒绝", False, "没有被拒绝")
except ValueError as e:
    check("站姿下右肩 roll +10°（往里收）手会碰到大腿：计划被拒绝", "自碰撞" in str(e) and "right_wrist_roll_link" in str(e), str(e))
pr = plan_tool("jog_joint", {"joint": "right_shoulder_roll", "delta_deg": -10}, q0, names, checker)
check("反方向 −10°（往外张开）可以，照样能核对这个关节的方向", pr["collision"]["ok"])
pl = plan_look(q0, names, 30, 10)
pl_c = plan_tool("look", {"yaw_deg": 30, "pitch_deg": 10}, q0, names, checker)
check("look 只查头和两只手臂之间的部件对（手臂没动，别的间隙不变），且帧和不查时完全一样",
      pl_c["collision"]["ok"] and pl_c["collision"]["pairs_checked"] == 12 and pl_c["frames"] == pl["frames"]
      and pl["collision"] is None, f"查了 {pl_c['collision']['pairs_checked']} 对")
R = math.radians
Z = {"right_shoulder_pitch": R(-60), "right_shoulder_roll": R(-10), "right_shoulder_yaw": R(30), "right_elbow": R(90)}
X = {"right_shoulder_pitch": R(15), "right_shoulder_roll": R(-10), "right_shoulder_yaw": R(60), "right_elbow": R(90)}
pm = plan_motion(start, [Segment(Z, 2.0, 0.0, "到 Z"), Segment(X, 2.0, 0.5, "到 X"), Segment(Z, 2.0, 0.0, "回 Z")])
rm = checker.check(pm["frames"], q0)
check("多段动作会查中途中止的释放路径：计划本身每帧都安全（≥ 2 cm），但从中间某帧中止、手臂沿直线回站姿时会碰到右胯 → 拒绝",
      min(rm["per_frame_cm"]) >= c.MIN_CLEARANCE_M * 100 and not rm["ok"] and rm["worst"]["phase"] == "abort_release"
      and rm["abort_paths_checked"] > 0, f"计划帧最小 {min(rm['per_frame_cm'])} cm；{rm.get('violation', '')}")
try:
    ActionManager(deliver=lambda m: None, get_joint_angles=lambda: q0.copy(), joint_names=names, target="真机",
                  pose_source="测试", real_robot=True)
    check("发给真机的 ActionManager 不带自碰撞检查时拒绝创建", False)
except ValueError as e:
    check("发给真机的 ActionManager 不带自碰撞检查时拒绝创建", True, str(e))

# ------------------------------------------------------------------ 1d
print("\n[1d] point_right：IK 求解 + 自碰撞检查")
import mujoco  # noqa: E402

from robot_view.motion.ik import direction as point_dir  # noqa: E402
from robot_view.tools import config as tool_c  # noqa: E402

fk_d = mujoco.MjData(r1.model)
B_TORSO = mujoco.mj_name2id(r1.model, mujoco.mjtObj.mjOBJ_BODY, "torso_link")
B_HAND = mujoco.mj_name2id(r1.model, mujoco.mjtObj.mjOBJ_BODY, "right_wrist_roll_link")


def hand_dir_err(q35, az, el) -> float:
    """独立用正运动学算：右手轴线（wrist_roll_link 局部 x）和目标方向（上身坐标系）的夹角，度。"""
    fk_d.qpos[:] = r1.model.qpos0
    r1.write_joint_angles(fk_d, np.asarray(q35, dtype=float))
    mujoco.mj_kinematics(r1.model, fk_d)
    ax = fk_d.xmat[B_TORSO].reshape(3, 3).T @ fk_d.xmat[B_HAND].reshape(3, 3)[:, 0]
    return math.degrees(math.acos(max(-1.0, min(1.0, float(ax @ point_dir(az, el))))))


pd = TOOLS["point_right"].declaration()["parameters"]
check("point_right 不给 LLM（只在审核页面用），LLM 指东西走 point_at",
      "point_right" not in decl and "point_at" in decl and not TOOLS["point_right"].expose_to_llm)
check("point_right 参数：必填方位角 / 仰角，范围 = 配置（−90～+20°，−20～+45°）",
      pd["required"] == ["azimuth_deg", "elevation_deg"]
      and (pd["properties"]["azimuth_deg"]["minimum"], pd["properties"]["azimuth_deg"]["maximum"]) == tool_c.POINT_AZIMUTH_RANGE
      and (pd["properties"]["elevation_deg"]["minimum"], pd["properties"]["elevation_deg"]["maximum"]) == tool_c.POINT_ELEVATION_RANGE)
pp = plan_tool("point_right", {"azimuth_deg": -45, "elevation_deg": 10}, q0, names, checker)
arm4 = {BY_NAME[n].slot for n in ("right_shoulder_pitch", "right_shoulder_roll", "right_shoulder_yaw", "right_elbow")}
moved_p = {s_ for s_ in ARM_SDK_SLOTS if any(abs(q_of(f, s_) - start[s_]) > 1e-6 for f in pp["frames"])}
q_end = q0.copy()
for s_ in ARM_SDK_SLOTS:
    q_end[s_] = pp["target_q"][str(s_)]
err_fk = hand_dir_err(q_end, -45, 10)
check("指向 (−45°, +10°)：只动右臂 4 个关节（腕 roll 不动），独立正运动学验证手的轴线误差 < 1°",
      moved_p <= arm4 and len(moved_p) >= 3 and err_fk < 1.0, f"动了 {len(moved_p)} 个关节，误差 {err_fk:.2f}°，{pp['effective']['ik']}")
check("计划带自碰撞报告且通过，生效参数写明 IK 误差和 4 个关节角",
      pp["collision"]["ok"] and pp["effective"]["pointing_err_deg"] < 1 and len(pp["effective"]["joints_deg"]) == 4)
pc2 = plan_tool("point_right", {"azimuth_deg": 60, "elevation_deg": 0}, q0, names, checker)
check("方位角超范围（+60° 往左）截到 +20° 并给出警告", pc2["effective"]["azimuth_deg"] == tool_c.POINT_AZIMUTH_RANGE[1]
      and any("超出范围" in w for w in pc2["warnings"]), pc2["warnings"][0])
expect_error("指不到的方向（+20°, +45°：上臂会碰到头）被拒绝并说明原因", ValueError,
             lambda: plan_tool("point_right", {"azimuth_deg": 20, "elevation_deg": 45}, q0, names, checker))
expect_error("没有自碰撞检查器时不做指向", ValueError,
             lambda: plan_tool("point_right", {"azimuth_deg": -45, "elevation_deg": 10}, q0, names, None))
grid_bad, grid_err, grid_n = [], 0.0, 0
for g_el in (-20, 0, 20, 40):
    for g_az in (-90, -60, -30, 0, 15):
        grid_n += 1
        try:
            g = plan_tool("point_right", {"azimuth_deg": g_az, "elevation_deg": g_el, "hold_s": 0}, q0, names, checker)
            qe = q0.copy()
            for s_ in ARM_SDK_SLOTS:
                qe[s_] = g["target_q"][str(s_)]
            grid_err = max(grid_err, hand_dir_err(qe, g_az, g_el))
        except ValueError as e:
            grid_bad.append(((g_az, g_el), str(e)[:40]))
check(f"范围内方向网格（{grid_n} 个，每 30° / 20°）全部可达、通过自碰撞检查，独立验证指向误差 < 1°",
      not grid_bad and grid_err < 1.0, f"最大误差 {grid_err:.2f}°" + (f"；不行的：{grid_bad}" if grid_bad else ""))

print("\n[1e] point_at：画面位置 + 距离 → 方向（motion/camera.py）→ 和 point_right 同一套 IK")
import os  # noqa: E402

from robot_view.motion import camera as cam_mod  # noqa: E402

_env_keep = {k: os.environ.get(k) for k in ("DEVICE", "MAC_CAMERA_HFOV", "MAC_CAMERA_ASPECT", "MAC_CAMERA_PITCH_DOWN",
                                            "MAC_CAMERA_LENS", "R1_CAMERA_HFOV", "R1_CAMERA_LENS", "R1_CAMERA_ASPECT",
                                            "R1_CAMERA_PITCH_DOWN")}
for k in _env_keep:
    os.environ.pop(k, None)
os.environ["DEVICE"] = "mac"
try:
    pa_d = decl["point_at"]["parameters"]
    check("point_at 给 LLM：必填 x / y / distance_m，x、y 范围 0–1000",
          pa_d["required"] == ["x", "y", "distance_m"]
          and (pa_d["properties"]["x"]["minimum"], pa_d["properties"]["x"]["maximum"]) == (0.0, 1000.0))
    geo = cam_mod.CameraGeometry(r1)
    mac_cam = cam_mod.active_camera()
    # 往返：上身坐标系里取一个已知点 → 投影到画面 → point_at → 应该回到同一个点、方向 = 从右肩看过去
    P = np.array([2.0, -0.6, 0.35])
    px, py, pdist = geo.project(mac_cam, q0, P)
    pa = plan_tool("point_at", {"x": px, "y": py, "distance_m": pdist}, q0, names, checker)
    loc = geo.locate(mac_cam, q0, px, py, pdist)
    xyz_err = float(np.linalg.norm(np.array(pa["effective"]["target_xyz_m"]) - P))
    q_pa = q0.copy()
    for s_ in ARM_SDK_SLOTS:
        q_pa[s_] = pa["target_q"][str(s_)]
    pa_err = hand_dir_err(q_pa, pa["effective"]["azimuth_deg"], pa["effective"]["elevation_deg"])
    check("往返：已知点投影到画面再交给 point_at，还原出同一个点（< 1 cm），手的轴线指向从右肩看过去的方向（< 1°）",
          xyz_err < 0.01 and pa_err < 1.0 and abs(pa["effective"]["azimuth_deg"] - loc.azimuth_deg) < 0.1,
          f"画面 ({px:.0f}, {py:.0f})、{pdist:.2f} m → 方位 {pa['effective']['azimuth_deg']:+.1f}°、仰角 "
          f"{pa['effective']['elevation_deg']:+.1f}°，还原误差 {xyz_err * 100:.2f} cm，指向误差 {pa_err:.2f}°")
    check("没设 MAC_CAMERA_HFOV 时计划带\"相机参数没标定\"的警告", any("没标定" in w for w in pa["warnings"]), pa["warnings"][:1])
    check(f"抬手时间固定 {tool_c.POINT_AT_MOVE_S:g} s：不给模型 move_s 参数，计划里 move 段 ≥ {tool_c.POINT_AT_MOVE_S:g} s",
          "move_s" not in pa_d["properties"] and pa["segments"][0]["move_s"] >= tool_c.POINT_AT_MOVE_S,
          f"move_s = {pa['segments'][0]['move_s']} s")
    expect_error("模型硬传 move_s 时拒绝（未知参数）", ValueError,
                 lambda: plan_tool("point_at", {"x": px, "y": py, "distance_m": pdist, "move_s": 1}, q0, names, checker))
    expect_error("画面最左边（物体在左前方，超出右手范围）被拒绝并说明在哪边", ValueError,
                 lambda: plan_tool("point_at", {"x": 30, "y": 500, "distance_m": 2.0}, q0, names, checker))
    expect_error("太近的物体（画面中心、离相机 0.3 m）被拒绝", ValueError,
                 lambda: plan_tool("point_at", {"x": 520, "y": 560, "distance_m": 0.3}, q0, names, checker))
    q_head = q0.copy()
    q_head[HEAD_YAW] = math.radians(20)
    d_az = geo.locate(mac_cam, q_head, 500, 500, 5.0).azimuth_deg - geo.locate(mac_cam, q0, 500, 500, 5.0).azimuth_deg
    check("头向左转 20° 后，画面中心对应的方位角也跟着变（用实测头部角度做正运动学）", 17 < d_az < 23, f"变了 {d_az:+.1f}°")
    az60 = geo.locate(cam_mod.active_camera(), q0, 800, 500, 3.0).azimuth_deg
    os.environ.update(MAC_CAMERA_HFOV="70", MAC_CAMERA_ASPECT="4:3", MAC_CAMERA_PITCH_DOWN="-10")
    cam70 = cam_mod.active_camera()
    az70 = geo.locate(cam70, q0, 800, 500, 3.0).azimuth_deg
    el_up = geo.locate(cam70, q0, 500, 500, 3.0).elevation_deg - geo.locate(mac_cam, q0, 500, 500, 3.0).elevation_deg
    pa70 = plan_tool("point_at", {"x": 700, "y": 500, "distance_m": 3.0}, q0, names, checker)
    check(".env 的 MAC_CAMERA_HFOV / ASPECT / PITCH_DOWN 生效：视场角变大同一位置方位角更偏，相机朝上仰角变大，不再报\"没标定\"",
          cam70.hfov_deg == 70 and abs(cam70.aspect - 4 / 3) < 1e-9 and az70 < az60 - 3 and el_up > 5
          and not any("没标定" in w for w in pa70["warnings"]),
          f"x=800：60° → {az60:+.1f}°，70° → {az70:+.1f}°；下倾 −10° 后画面中心仰角 {el_up:+.1f}°")
    os.environ["MAC_CAMERA_HFOV"] = "abc"
    expect_error("MAC_CAMERA_HFOV 写错（不是数字）时报错说明", ValueError, cam_mod.active_camera)
    os.environ["DEVICE"] = "r1"
    r1_default = cam_mod.active_camera()
    os.environ.update(R1_CAMERA_LENS="pinhole", R1_CAMERA_HFOV="120")
    r1_env = cam_mod.active_camera()
    check("DEVICE=r1：默认 146° 等距鱼眼、没标定；.env 的 R1_CAMERA_LENS / HFOV 生效并算作已标定",
          (r1_default.lens, r1_default.hfov_deg, r1_default.verified) == ("fisheye", 146.0, "")
          and (r1_env.lens, r1_env.hfov_deg) == ("pinhole", 120.0) and r1_env.verified,
          f"默认 {r1_default.lens} {r1_default.hfov_deg:g}° → .env {r1_env.lens} {r1_env.hfov_deg:g}°")
    os.environ["R1_CAMERA_LENS"] = "wide"
    expect_error("R1_CAMERA_LENS 写错（不是 fisheye / pinhole）时报错说明", ValueError, cam_mod.active_camera)
finally:
    for k, v in _env_keep.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

# ------------------------------------------------------------------ 2
# 宇树官方 example/r1/high_level/r1_arm_sdk_dds_example.cpp 的 KP / KD 表（2026-11-18 核对），按槽位写死在这里，
# 防止改关节表（motion/joints.py）时不小心改了增益
OFFICIAL_GAINS = {13: (50.0, 3.0), 15: (50.0, 2.0), 16: (50.0, 2.0), 17: (40.0, 2.0), 18: (40.0, 2.0), 19: (30.0, 2.0),
                  22: (50.0, 2.0), 23: (50.0, 2.0), 24: (40.0, 2.0), 25: (40.0, 2.0), 26: (30.0, 2.0), 29: (15.0, 1.0), 30: (15.0, 1.0)}
print("\n[2] 报文格式（完整的 unitree_hg LowCmd_）与官方接管 / 释放要求")
msgs = [f["msg"] for f in fr]
check("每帧 msg 恰好是 LowCmd_ 的 5 个字段，motor_cmd 35 个，每个是 MotorCmd_ 的 7 个字段",
      all(set(m) == {"mode_pr", "mode_machine", "motor_cmd", "reserve", "crc"} and len(m["motor_cmd"]) == NUM_MOTOR_CMD
          and all(set(mc) == {"mode", "q", "dq", "tau", "kp", "kd", "reserve"} for mc in m["motor_cmd"]) for m in msgs))
check(f"35 个槽位 mode 都是 config.ARM_SDK_MOTOR_MODE（{c.ARM_SDK_MOTOR_MODE}）；mode_machine / reserve / crc 全 0",
      all(all(mc["mode"] == c.ARM_SDK_MOTOR_MODE and mc["reserve"] == 0 for mc in m["motor_cmd"])
          and m["mode_machine"] == 0 and m["reserve"] == [0, 0, 0, 0] and m["crc"] == 0 for m in msgs))
check("13 个 arm_sdk 槽位：kp/kd = 官方表，dq = tau = 0；其余 22 个槽位 q/dq/tau/kp/kd 全 0",
      all(all((m["motor_cmd"][s]["kp"], m["motor_cmd"][s]["kd"]) == OFFICIAL_GAINS[s]
              and m["motor_cmd"][s]["dq"] == 0 and m["motor_cmd"][s]["tau"] == 0 for s in ARM_SDK_SLOTS)
          and all(all(m["motor_cmd"][s][k] == 0 for k in ("q", "dq", "tau", "kp", "kd"))
                  for s in range(NUM_MOTOR_CMD) if s not in ARM_SDK_SLOTS) for m in msgs))
check("所有浮点数都是 float32 精确值（写进 DDS 不会再变）",
      all(float(np.float32(mc[k])) == mc[k] for m in msgs for mc in m["motor_cmd"] for k in ("q", "dq", "tau", "kp", "kd")))
try:
    from unitree_sdk2py.idl.unitree_hg.msg.dds_ import LowCmd_, MotorCmd_
    ok = True
    for m in (msgs[0], msgs[150], msgs[-1]):
        obj = LowCmd_(mode_pr=m["mode_pr"], mode_machine=m["mode_machine"],
                      motor_cmd=[MotorCmd_(**mc) for mc in m["motor_cmd"]], reserve=list(m["reserve"]), crc=m["crc"])
        back = LowCmd_.deserialize(obj.serialize())        # CDR 序列化 / 反序列化，只在内存里，不联网
        rebuilt = {"mode_pr": back.mode_pr, "mode_machine": back.mode_machine, "reserve": list(back.reserve), "crc": back.crc,
                   "motor_cmd": [{"mode": x.mode, "q": x.q, "dq": x.dq, "tau": x.tau, "kp": x.kp, "kd": x.kd,
                                  "reserve": x.reserve} for x in back.motor_cmd]}
        ok = ok and rebuilt == m
    check("用 unitree_sdk2py 的 LowCmd_ 序列化再反序列化，和存的逐字段完全一样", ok, f"{len(obj.serialize())} 字节/条")
except ImportError as e:
    check("用 unitree_sdk2py 的 LowCmd_ 序列化再反序列化", False, f"unitree_sdk2py 不可用：{e}")
check("官方·接管：第一帧在同一条消息里 = 权重 100 + 13 个关节 q = 实测 + 增益已写入",
      msgs[0]["mode_pr"] == 100 and all(abs(msgs[0]["motor_cmd"][s]["q"] - start[s]) < 1e-6
                                        and msgs[0]["motor_cmd"][s]["kp"] > 0 for s in ARM_SDK_SLOTS))
steps = [b["mode_pr"] - a["mode_pr"] for a, b in zip(msgs, msgs[1:])]
rel = [m["mode_pr"] for f, m in zip(fr, msgs) if f["phase"] == "release"]
check("官方·释放：权重从不跳降（相邻两帧最多降 1），release 用 1 s（100 帧 @100 Hz）线性降到 0",
      min(steps) >= -1 and max(steps) <= 0 and len(rel) == round(c.RELEASE_S * c.FRAME_HZ) and rel[-1] == 0
      and all(abs(w - round(100 * (1 - (k + 1) / len(rel)))) <= 1 for k, w in enumerate(rel)), f"release 权重 {rel[0]}→{rel[-1]}")

# ------------------------------------------------------------------ 3
print("\n[3] 存盘、审核与发送（发送目标换成一个记录器，不连仿真）")
sent: list[dict] = []
pose = {"q": q0.copy()}
tmpdir = Path(tempfile.mkdtemp(prefix="r1_plans_"))
mgr = ActionManager(deliver=sent.append, get_joint_angles=lambda: pose["q"].copy(), joint_names=names,
                    target="记录器", pose_source="测试", plan_dir=tmpdir, review=True, frame_period=0.0, collision=checker)
s = look(mgr, 30, -20, 1.5, 2.0)
time.sleep(0.05)
on_disk = json.loads(Path(s["file"]).read_text(encoding="utf-8"))
check("审核开：生成后状态\"待审核\"，一帧都没发", s["status"] == "pending" and not sent)
check("计划文件已写入、能解析，帧数一致", Path(s["file"]).is_file() and len(on_disk["frames"]) == s["n_frames"],
      f"{Path(s['file']).name}，{Path(s['file']).stat().st_size // 1024} KB")
mgr.approve(s["id"])
mgr.wait(5)
st = mgr._get(s["id"])
log1 = read_jsonl(st["sent_file"])
check("确认发送后全部发完，状态\"已完成\"", st["status"] == "done" and st["sent"] == s["n_frames"], f"{st['sent']} 帧")
check("发出去的消息 = 计划文件里每帧的 msg", sent == [f["msg"] for f in on_disk["frames"]])
check("发送记录 .sent.jsonl 一条不少，内容和发出去的完全一样", [e["msg"] for e in log1] == sent
      and all(e["source"] == "plan" for e in log1), f"{len(log1)} 行，{Path(st['sent_file']).name}")
check("发送记录每一行都带实测关节角 measured_q（13 个 arm_sdk 关节，这里是记录器的固定姿态）",
      all(set(e["measured_q"]) == {str(x) for x in ARM_SDK_SLOTS} and abs(e["measured_q"]["30"] - q0[30]) < 1e-4 for e in log1))
tr1 = st["tracking"]
check("发送结束后算出跟踪误差：只列在动的头部两个关节；姿态不动时停稳误差 = 指令 − 起始（俯仰 −20°、偏航 +30°）",
      set(tr1) == {"head_pitch", "head_yaw"} and abs(tr1["head_pitch"]["end_err_deg"] - (-20 - math.degrees(q0[29]))) < 0.05
      and abs(tr1["head_yaw"]["end_err_deg"] - (30 - math.degrees(q0[30]))) < 0.05, str(tr1))
sl = mgr.sent_log(s["id"])
check("sent_log() 返回实测数据给审核页面（不含报文）", len(sl["rows"]) == len(log1) and "msg" not in sl["rows"][0]
      and sl["rows"][0]["measured_q"] == log1[0]["measured_q"] and sl["tracking"] == tr1)
try:
    mgr.approve(s["id"])
    check("已完成的计划不能再发", False)
except ActionError:
    check("已完成的计划不能再发", True)

s2 = look(mgr, -10, 10)
check("拒绝：待审核 → 已拒绝", mgr.reject(s2["id"])["status"] == "rejected")

sent.clear()
mgr.set_review(False)
s3 = look(mgr, 10, 0)
mgr.wait(5)
check("审核关：生成后立即发送并完成", mgr._get(s3["id"])["status"] == "done" and len(sent) == s3["n_frames"])
mgr.set_review(True)

s4 = look(mgr, 20, 0)
Path(s4["file"]).write_text(Path(s4["file"]).read_text(encoding="utf-8").replace('"mode_pr":100', '"mode_pr":99', 1), encoding="utf-8")
try:
    mgr.approve(s4["id"])
    check("计划文件被改过：拒绝发送", False)
except ActionError as e:
    check("计划文件被改过：拒绝发送", mgr._get(s4["id"])["status"] == "failed", str(e))

s5 = look(mgr, 20, 0)
pose["q"][HEAD_YAW] += math.radians(10)            # 生成之后机器人的头转了 10°
try:
    mgr.approve(s5["id"])
    check("机器人姿势变了：拒绝发送", False)
except ActionError as e:
    check("机器人姿势变了：拒绝发送", mgr._get(s5["id"])["status"] == "failed", str(e))
pose["q"] = q0.copy()

sent.clear()
slow = ActionManager(deliver=sent.append, get_joint_angles=lambda: pose["q"].copy(), joint_names=names,
                     target="记录器", pose_source="测试", plan_dir=tmpdir, review=True, frame_period=0.002, collision=checker)
s6 = look(slow, 30, 0)
slow.approve(s6["id"])
time.sleep(0.1)
slow.abort()
slow.wait(5)
st6 = slow._get(s6["id"])
log6 = read_jsonl(st6["sent_file"])
plan_part = [e for e in log6 if e["source"] == "plan"]
rel_part = [e for e in log6 if e["source"] == "abort_release"]
last_plan_msg = plan_part[-1]["msg"]
check("中止：计划剩下的帧不再发，状态\"已中止\"", st6["status"] == "aborted" and 0 < st6["sent"] < s6["n_frames"],
      f"发出计划帧 {st6['sent']}/{s6['n_frames']}")
check("中止后改发平滑释放：100 帧，权重从 100 线性降到 0，最后一条是 0",
      len(rel_part) == round(c.RELEASE_S * c.FRAME_HZ) == st6["release_frames"] and rel_part[-1]["msg"]["mode_pr"] == 0
      and all(b["msg"]["mode_pr"] <= a["msg"]["mode_pr"] for a, b in zip([plan_part[-1]] + rel_part, rel_part)),
      f"{[e['msg']['mode_pr'] for e in rel_part[:3]]} … {rel_part[-1]['msg']['mode_pr']}")
check("释放期间除权重外每个字段都和最后一条计划帧相同（关节停在原处）",
      all({**e["msg"], "mode_pr": None} == {**last_plan_msg, "mode_pr": None} for e in rel_part))
check("发送记录包含计划帧 + 释放帧，和实际发出的一致", [e["msg"] for e in log6] == sent)

print("\n[3b] 孪生模式（deliver=None，对真机只读）")
twin = ActionManager(deliver=None, get_joint_angles=lambda: q0.copy(), joint_names=names,
                     target="真机（未启用）", pose_source="静态站姿", plan_dir=tmpdir, review=True, frame_period=0.0,
                     collision=checker)
t1 = look(twin, 30, -20, 1.5, 2.0)
t1_plan = json.loads(Path(t1["file"]).read_text(encoding="utf-8"))
check("同样能生成并存盘，帧和仿真模式算出来的一样（只差元数据）",
      t1_plan["frames"] == on_disk["frames"] and t1_plan["start_pose_source"] == "静态站姿")
try:
    twin.approve(t1["id"])
    check("确认发送被拒绝，计划仍是\"待审核\"", False)
except ActionError as e:
    check("确认发送被拒绝，计划仍是\"待审核\"", twin._get(t1["id"])["status"] == "pending", str(e))
twin.set_review(False)
t2 = look(twin, 10, 0)
check("审核关也不会发送，停在\"待审核\"，没有发送记录",
      t2["status"] == "pending" and twin.status()["can_send"] is False and not Path(t2["sent_file"]).exists())

# ------------------------------------------------------------------ 4
print("\n[4] 在仿真里执行（不开线程：每条消息之后推进 5 个物理步 = 10 ms）")
sim.reset()
for _ in range(500):                                # 先站 1 s
    sim.step()
q = sim.joint_angles()
p = plan_look(q, names, 40, -20, 1.5, 2.0)
per = round(1 / c.FRAME_HZ / sim_c.TIMESTEP)
hold_err = worst_tilt = worst_other = 0.0
q_start = q.copy()
legs = [s.slot for s in r1.slots if not s.placeholder and s.slot <= 12]
for f in p["frames"]:
    sim.receive_arm_sdk(f["msg"])
    for _ in range(per):
        sim.step()
    q = sim.joint_angles()
    worst_tilt = max(worst_tilt, tilt_deg(sim.data.qpos))
    worst_other = max(worst_other, max(abs(math.degrees(q[s] - q_start[s])) for s in others + legs))
    if f["phase"] == "hold":
        hold_err = max(hold_err, abs(math.degrees(q[29]) + 20), abs(math.degrees(q[30]) - 40))
for _ in range(500):                                # release 之后再等 1 s
    sim.step()
q = sim.joint_angles()
check("hold 阶段头跟上目标（误差 < 3°）", hold_err < 3, f"最大 {hold_err:.1f}°")
check("release 后头回到正前方（< 2°）", abs(math.degrees(q[29] - q_start[29])) < 2 and abs(math.degrees(q[30] - q_start[30])) < 2,
      f"俯仰 {math.degrees(q[29]):+.1f}° 偏航 {math.degrees(q[30]):+.1f}°")
check("全程身体倾斜 < 3°", worst_tilt < 3, f"最大 {worst_tilt:.2f}°")
check("手臂、腰、腿全程偏离起始 < 2°（只有头在动）", worst_other < 2, f"最大 {worst_other:.2f}°")
check("动作结束后 arm_sdk 权重为 0", sim.stand_in.arm_w == 0.0)

print("\n[4b] 经 ActionManager 发给仿真：发送记录里的实测角度跟着动作走，跟踪误差合理")
for _ in range(500):
    sim.step()


def deliver_and_step(m):                # 每条消息之后推进 10 ms 物理，和真实的 100 Hz 节奏一致
    sim.receive_arm_sdk(m)
    for _ in range(per):
        sim.step()


simmgr = ActionManager(deliver=deliver_and_step, get_joint_angles=sim.joint_angles, joint_names=names, target="仿真",
                       pose_source="仿真实测", plan_dir=tmpdir, review=False, frame_period=0.0, collision=checker)
ss = simmgr.create_plan("jog_joint", {"joint": "right_elbow", "delta_deg": 10})
simmgr.wait(10)
st_s = simmgr._get(ss["id"])
log_s = read_jsonl(st_s["sent_file"])
el = str(BY_NAME["right_elbow"].slot)
hold_rows = [e for e in log_s if e["phase"] == "hold"]
moved = math.degrees(hold_rows[-1]["measured_q"][el] - log_s[0]["measured_q"][el])
tr_s = st_s["tracking"]["right_elbow"]
check("实测肘关节在 hold 时比起始多转了约 10°（误差 < 2°）", st_s["status"] == "done" and abs(moved - 10) < 2, f"实测转了 {moved:+.1f}°")
check("跟踪误差：停稳后 < 2°，全程最大 < 10°（move 阶段实测比指令晚一点）",
      abs(tr_s["end_err_deg"]) < 2 and tr_s["max_err_deg"] < 10, f"停稳后 {tr_s['end_err_deg']:+.2f}°，全程最大 {tr_s['max_err_deg']}°")

print("\n[4c] point_right 在仿真里执行：停稳后实测姿态的手确实指向目标方向")
for _ in range(500):
    sim.step()
sp_ = simmgr.create_plan("point_right", {"azimuth_deg": -60, "elevation_deg": 20, "hold_s": 1.0})
simmgr.wait(15)
st_p = simmgr._get(sp_["id"])
log_p = read_jsonl(st_p["sent_file"])
q_hold = sim.joint_angles().copy()
last_hold = [e for e in log_p if e["phase"] == "hold"][-1]["measured_q"]
for k_, v_ in last_hold.items():
    q_hold[int(k_)] = v_
err_sim = hand_dir_err(q_hold, -60, 20)
check("发送完成；hold 末尾的实测关节角算出来，手指向 (−60°, +20°) 的误差 < 5°",
      st_p["status"] == "done" and err_sim < 5, f"误差 {err_sim:.1f}°；跟踪误差 {st_p['tracking']}")
check("全程身体倾斜 < 3°（抬手不会把机器人带倒）", tilt_deg(sim.data.qpos) < 3, f"结束时 {tilt_deg(sim.data.qpos):.2f}°")

# ------------------------------------------------------------------ 5
print("\n[5] 接收端超时")
sim.receive_arm_sdk(p["frames"][200]["msg"])      # 一条权重 100 的消息，然后再也不发
for _ in range(round(0.5 / sim_c.TIMESTEP)):
    sim.step()
w_mid = sim.stand_in.arm_w
for _ in range(round((sim_c.ARM_SDK_TIMEOUT_S + 1 / sim_c.ARM_SDK_FADE_RATE) / sim_c.TIMESTEP)):
    sim.step()
check(f"{sim_c.ARM_SDK_TIMEOUT_S} s 内保持最后一条，之后权重降到 0", w_mid == 1.0 and sim.stand_in.arm_w == 0.0,
      f"0.5 s 时 {w_mid}，之后 {sim.stand_in.arm_w}")

# ------------------------------------------------------------------ 6
print("\n[6] voice_chat 侧只转发声明过的动作（不连网：替换掉 HTTP 函数）")
import asyncio  # noqa: E402

from google.genai import types as gtypes  # noqa: E402

from model_output.actions import robot_view_client as rvc  # noqa: E402

http_calls: list[tuple] = []


def fake_http(method, path, body=None):
    http_calls.append((method, path, body))
    if path == "/api/tools":
        return 200, {"declarations": tool_declarations()}
    return 200, {"id": 1, "status": "pending", "effective": {}, "duration_s": 1.0, "warnings": []}


class FakeSession:
    def __init__(self):
        self.sent = []

    async def send_tool_response(self, *, function_responses):
        self.sent.extend(function_responses)


real_http = rvc._http
rvc._http = fake_http
try:
    decls = rvc.load_robot_tools()
    sess = FakeSession()
    call = gtypes.LiveServerToolCall(function_calls=[
        gtypes.FunctionCall(id="a", name="look", args={"yaw_deg": 10, "pitch_deg": 0}),
        gtypes.FunctionCall(id="b", name="jog_joint", args={"joint": "right_elbow", "delta_deg": 10})])
    asyncio.run(rvc.handle_tool_call(sess, call))
finally:
    rvc._http = real_http
posts = [c_ for c_ in http_calls if c_[0] == "POST"]
check("启动时只拿到给 LLM 的声明（look、point_at），没有 point_right、jog_joint",
      [d.name for d in decls] == [d["name"] for d in tool_declarations()]
      and not {"jog_joint", "point_right"} & {d.name for d in decls},
      ", ".join(d.name for d in decls))
check("LLM 调 look 照常转发；编出 jog_joint 时不发 HTTP、直接回错误",
      posts == [("POST", "/api/tools/look", {"yaw_deg": 10, "pitch_deg": 0})]
      and sess.sent[0].response.get("status") == "pending" and "not an available tool" in sess.sent[1].response.get("error", ""),
      f"转发 {len(posts)} 次；jog_joint → {sess.sent[1].response}")

import cv2  # noqa: E402

_jpg = cv2.imencode(".jpg", np.full((360, 640, 3), 128, np.uint8))[1].tobytes()
_dump_keep = rvc.config.POINT_DUMP_DIR
rvc._http = lambda m, p, b=None: (200, {"id": 7, "status": "pending", "warnings": [],
                                        "effective": {"azimuth_deg": -30.0, "elevation_deg": 5.0}})
try:
    with tempfile.TemporaryDirectory() as _td:
        rvc.config.POINT_DUMP_DIR = _td
        sess2 = FakeSession()
        asyncio.run(rvc.handle_tool_call(sess2, gtypes.LiveServerToolCall(function_calls=[
            gtypes.FunctionCall(id="c", name="point_at", args={"x": 700, "y": 400, "distance_m": 2})]),
            latest_frame=lambda: _jpg))
        saved = sorted(Path(_td).glob("*.jpg"))
        img_ok = bool(saved) and cv2.imread(str(saved[0])) is not None and cv2.imread(str(saved[0])).shape[:2] == (360, 640)
        asyncio.run(rvc.handle_tool_call(FakeSession(), gtypes.LiveServerToolCall(function_calls=[
            gtypes.FunctionCall(id="d", name="look", args={"yaw_deg": 5, "pitch_deg": 0})]), latest_frame=lambda: _jpg))
        n_after_look = len(list(Path(_td).glob("*.jpg")))
finally:
    rvc._http = real_http
    rvc.config.POINT_DUMP_DIR = _dump_keep
check("LLM 调 point_at：照常转发并回复；把模型给的 (x, y) 标在它最后看到的那一帧上存盘（look 不存）",
      sess2.sent and sess2.sent[0].response.get("status") == "pending" and img_ok and len(saved) == 1 and n_after_look == 1,
      saved[0].name if saved else "没有存下标点图")

print()
if failed:
    print(f"❌ {failed} 条断言没过")
    sys.exit(1)
print("✅ 全部通过")
