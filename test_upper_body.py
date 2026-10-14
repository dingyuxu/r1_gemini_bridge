"""
上半身分步测试工具。每一步都要显式指定，默认什么都不发。

  .venv/bin/python test_upper_body.py check            # 只读：Dev 模式? 谁在发 lowcmd? 关节角? A5/A7?
  .venv/bin/python test_upper_body.py hold  [秒]       # 发指令但目标=当前姿态：手臂只是"被扶住"，不动
  .venv/bin/python test_upper_body.py nod              # 点头两下（头部，幅度 ~14°）
  .venv/bin/python test_upper_body.py wave             # 右手挥手（先抬臂 1.8s，再小幅摆 2 次，回位）

前提：机器人在 Dev 模式（遥控器 Damping -> Dev），手臂周围 1 m 无人无障碍。
腿和腰在任何一步都不会收到指令（代码里有硬断言）。
"""
import json
import logging
import os
import sys
import time

from dotenv import load_dotenv

load_dotenv(".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")

from r1_upper_body import R1UpperBody, UpperBodyConfig  # noqa: E402

IFACE = os.getenv("ROBOT_IFACE", "en7")
ARM_DOF = int(os.getenv("R1_ARM_DOF", "5"))


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("check", "hold", "nod", "wave"):
        print(__doc__); return 2
    step = sys.argv[1]
    ub = R1UpperBody(UpperBodyConfig(iface=IFACE, arm_dof=ARM_DOF))

    rep = ub.preflight()
    print("=== 只读检查 ===")
    for k, v in rep.items():
        print(f"  {k}: {json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v}")
    if step == "check":
        print("\n结论:", "✅ 可以进入 hold 测试" if rep["ok_to_start"] else "❌ 条件不满足，见上面各项")
        if rep.get("a7_slots_alive") and ARM_DOF == 5:
            print("提示: 检测到 20/21/27/28 槽位有读数，这可能是 A7 机型，请在 .env 设 R1_ARM_DOF=7")
        return 0

    if not rep["ok_to_start"]:
        print("\n❌ 预检未通过，不发送任何指令。"); return 1

    print(f"\n即将执行 [{step}]：手臂周围请保持无人。按 Enter 继续，Ctrl-C 取消。")
    try:
        input()
    except KeyboardInterrupt:
        print("已取消"); return 0

    try:
        ub.start()
        if step == "hold":
            secs = float(sys.argv[2]) if len(sys.argv) > 2 else 5.0
            print(f"保持当前姿态 {secs:.0f}s（手臂应纹丝不动，只是变'硬'一点）...")
            ub.hold(secs)
        elif step == "nod":
            ub.nod(2)
        elif step == "wave":
            ub.wave_right(cycles=2, amplitude_deg=20)
    except KeyboardInterrupt:
        print("\n中断 -> 回位并释放")
    finally:
        ub.stop(go_home=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
