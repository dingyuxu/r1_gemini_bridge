"""检查 R1 的 MuJoCo 模型能否加载、电机槽位表和真机对不对得上（不连机器人、不开网页），四步：
  1) 加载 assets/r1/scene_sim.xml，打印 body / 关节 / 执行器的数量
  2) 打印槽位表：槽位 → 执行器 → 关节 → qpos 地址，以及关节范围、是否占位
  3) 断言槽位布局：执行器正好 31 个；26 个真实槽位都是非占位关节、其余 5 个都是占位；槽位 15 / 29 / 30 的名字
  4) 断言按槽位读写：写进去的角度落在各自关节的 qpos 上，读回来一致
用法: .venv/bin/python -m checks.check_mujoco_model（在仓库根目录）
全部通过时最后一行是"✅ 全部通过"，退出码 0；否则对应那条打 ❌，退出码 1。
"""
import sys
import unicodedata

import mujoco
import numpy as np

from robot_view import config
from robot_view.model import ModelLayoutError, build_slot_table, load_r1

failed = 0


def check(desc: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  {'✅' if ok else '❌'} {desc}" + (f"  —— {detail}" if detail else ""))


def pad(text: str, width: int) -> str:
    """按终端显示宽度补空格到 width（一个汉字占两格，str.ljust 不认）。"""
    shown = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)
    return text + " " * max(0, width - shown)


# 1) 加载。这里先不走 load_r1()：布局不对时它会直接抛异常，那样就看不到下面这张表了
model = mujoco.MjModel.from_xml_path(str(config.SCENE_XML))
print(f"[模型] {config.SCENE_XML}  (mujoco {mujoco.__version__})")
print(f"       body {model.nbody} 个 / 关节 {model.njnt} 个 / 执行器 {model.nu} 个；qpos 长度 {model.nq}")

# 2) 槽位表
slots = build_slot_table(model)
print("\n[槽位表] 第 i 个执行器 = 槽位 i；qpos 地址由 actuator_trnid → jnt_qposadr 从模型里查出")
COLS = (("槽位", 6), ("执行器名", 26), ("关节名", 30), ("qpos 地址", 11), ("关节范围 (rad)", 22), ("是否占位", 8))
print("  " + "".join(pad(name, width) for name, width in COLS).rstrip())
for s in slots:
    cells = (
        f"{s.slot:>4}",
        s.actuator,
        s.joint,
        f"{s.qpos_adr:>4}",
        f"[{s.joint_range[0]:+.4f}, {s.joint_range[1]:+.4f}]" if s.joint_range else "无限位",
        "占位" if s.placeholder else "",
    )
    print("  " + "".join(pad(cell, width) for cell, (_, width) in zip(cells, COLS)).rstrip())

# 3) 槽位布局
print("\n[断言] 槽位布局")
expected_real = list(config.REAL_JOINT_SLOTS)                   # 0–13、15–19、22–26、29、30，来自宇树 SDK 的 joint_idx_in_idl
rest = [s.slot for s in slots if s.slot not in expected_real]   # 模型里其余的槽位，应该正好是 5 个占位

check("执行器正好 31 个", model.nu == 31, f"实际 {model.nu} 个")

wrong = [i for i in expected_real if i >= len(slots) or slots[i].placeholder]
check("26 个真实槽位都映射到非占位关节", len(expected_real) == 26 and not wrong,
      f"不是真实关节的槽位：{wrong}" if wrong else "")

wrong = [i for i in rest if not slots[i].placeholder]
check("其余 5 个槽位都是占位关节", len(rest) == 5 and not wrong,
      f"其余槽位 {rest}" + (f"，其中不是占位的：{wrong}" if wrong else ""))

for slot, name in ((15, "left_shoulder_pitch"), (29, "head_pitch"), (30, "head_yaw")):
    s = slots[slot] if slot < len(slots) else None
    check(f"槽位 {slot} 是 {name}", s is not None and s.actuator == name and s.joint == f"{name}_joint",
          f"执行器 {s.actuator}，关节 {s.joint}" if s else "没有这个槽位")

# model.py 加载时自己也做同样的核对，布局不对抛 ModelLayoutError；通过了才拿得到 R1Model
try:
    r1 = load_r1()
    check("robot_view.model.load_r1() 加载时的检查也通过", True)
except ModelLayoutError as e:
    r1 = None
    check("robot_view.model.load_r1() 加载时的检查也通过", False, str(e))

# 4) 按槽位读写：35 个槽位各写一个不同的角度，看它们落到了 qpos 的哪里、读回来是什么
if r1 is not None:
    print("\n[断言] 按槽位读写关节角")
    data = mujoco.MjData(r1.model)
    q = 0.005 * np.arange(1, config.NUM_MOTOR_SLOTS + 1)   # 槽位 i 写 0.005 × (i+1) rad
    # 期望结果照着槽位表一行一行算，不借用 model.py 里的索引数组
    expected_qpos = data.qpos.copy()
    expected_back = np.zeros(config.NUM_MOTOR_SLOTS)
    for s in slots:
        if not s.placeholder:
            expected_qpos[s.qpos_adr] = q[s.slot]
            expected_back[s.slot] = q[s.slot]

    r1.write_joint_angles(data, q)
    check("写：26 个真实关节的 qpos 变成各自槽位的值，其余 qpos（浮动基座、占位关节）没被碰",
          np.array_equal(data.qpos, expected_qpos))
    check("读：真实槽位读回写入的值，占位槽位和 31–34 读回 0",
          np.array_equal(r1.read_joint_angles(data), expected_back))

print()
if failed:
    print(f"❌ {failed} 条断言没过")
    sys.exit(1)
print("✅ 全部通过")
