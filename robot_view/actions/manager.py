"""
动作计划的存盘、审核和发送：先把一个动作的全部报文帧算好、存成本地文件，再（可选人工审核后）一帧一帧发出去。
仿真和孪生两种模式共用这一套；和模式有关的只有构造时传进来的两个函数 deliver / get_joint_angles。

    生成    create_look(参数)
              │ get_joint_angles() 读此刻的关节角作为起始姿势 → look.plan_look() 算出全部帧
              │ 写成 PLAN_DIR/<时间>_<编号>_look.json，记下文件的 sha256
              ▼
            ┌─ review 开（默认）─▶ 状态"待审核"，什么都不发；在 /review 页面查看每一帧
            │                        ├ 点"确认发送" approve() ─┐
            │                        └ 点"拒绝"     reject()    → 状态"已拒绝"
            └─ review 关 ─────────────────────────────────────┤
                                                              ▼
    发送    _start()：发送前两项核对，任一不过就"失败"、一帧都不发
              ① 文件的 sha256 和生成时一致（保证发出去的就是审核时看到的那份）
              ② 机器人此刻姿势和计划起始姿势相差 ≤ START_POSE_TOL_DEG（否则第一帧会让关节跳一下）
            发送线程：从文件读帧，按 FRAME_HZ 节奏逐帧调用 deliver(frame["msg"])（完整的 LowCmd_）
              每条实际发出的消息同时写进发送记录 <计划名>.sent.jsonl（和计划文件同目录）
              全部发完 → "已完成"（计划最后一帧权重已是 0）
              点"中止" abort() / 发送出错 / 程序退出 → 不再发计划剩下的帧，改发 1 s 的平滑释放：
                以最后发出的那条为准，只把权重线性降到 0，其余字段不变（官方要求：不能把权重直接置 0）

发给谁（deliver）：
    DEVICE=mac  Simulator.receive_arm_sdk —— 交给仿真里的运控替身，相当于往 rt/arm_sdk 发布一条 LowCmd_
    DEVICE=r1   ArmSdkPublisher.send —— 发布到真机的 rt/arm_sdk（unitree_hg LowCmd_）；
                同时传入 check_safe = TwinRobot.check_safe，发送前和每帧都检查真机状态，有问题立即中止并平滑释放
    deliver=None 时不能发送：可以生成、存盘、审核，但"确认发送"会被拒绝（409）

同一时间只发一个计划。审核开关 review 可以在页面上随时切换，只对本次运行有效。
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from . import config
from .arm_sdk import ARM_SDK_SLOTS
from .look import plan_look

log = logging.getLogger("robot_view.actions")

STATUS_TEXT = {"pending": "待审核", "sending": "发送中", "done": "已完成",
               "rejected": "已拒绝", "aborted": "已中止", "failed": "失败"}


class ActionError(RuntimeError):
    """当前状态下不能做这个操作（比如正在发送时又要发送）。"""


def write_plan_file(path: Path, plan: dict) -> None:
    """计划存成 JSON：前面是概要（缩进排版），frames 每帧占一行，方便直接打开文件看。"""
    head = {k: v for k, v in plan.items() if k != "frames"}
    text = json.dumps(head, ensure_ascii=False, indent=2)
    lines = ",\n".join("    " + json.dumps(f, ensure_ascii=False, separators=(",", ":")) for f in plan["frames"])
    path.write_text(text[:-2] + ',\n  "frames": [\n' + lines + "\n  ]\n}\n", encoding="utf-8")


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sent_log_path(plan_file: Path) -> Path:
    """计划文件对应的发送记录：同目录、同名，后缀 .sent.jsonl（每行一条实际发出的 LowCmd_）。"""
    return plan_file.with_name(plan_file.stem + ".sent.jsonl")


class ActionManager:
    def __init__(self, deliver: Optional[Callable[[dict], None]], get_joint_angles: Callable[[], np.ndarray],
                 joint_names: dict[int, str], target: str, pose_source: str, plan_dir: Path = config.PLAN_DIR,
                 review: bool = config.REVIEW_BEFORE_SEND, frame_period: float = 1.0 / config.FRAME_HZ,
                 check_safe: Optional[Callable[[], Optional[str]]] = None, real_robot: bool = False):
        """
        deliver          : 发出一条 LowCmd_；None = 不能发送
        get_joint_angles : 读此刻的关节角，35 个槽位；读不到时抛异常（比如真机状态断了）
        target           : 发送目标的说明，显示在审核页面上，如 "本地仿真"
        pose_source      : 起始姿势从哪来的说明，写进计划文件，如 "仿真实测"
        frame_period     : 两帧之间隔多久（秒）；检查脚本可以传 0，不等待、一口气发完
        check_safe       : 发送前和发送中每帧调用一次；返回字符串 = 有问题，立刻中止并平滑释放（真机用）
        real_robot       : 发送目标是不是真机（审核页面据此显示醒目提示）
        """
        self._deliver = deliver
        self._get_q = get_joint_angles
        self._check_safe = check_safe
        self.real_robot = real_robot
        self._names = joint_names
        self.target = target
        self.pose_source = pose_source
        self.plan_dir = Path(plan_dir)
        self.review = bool(review)
        self._period = frame_period
        self._lock = threading.Lock()
        self._plans: dict[int, dict] = {}     # 编号 → 概要（帧只在文件里）
        self._next_id = 1
        self._sending: Optional[int] = None   # 正在发送的计划编号
        self._abort = threading.Event()
        self._thread: Optional[threading.Thread] = None

    @property
    def can_send(self) -> bool:
        return self._deliver is not None

    def _read_q(self) -> np.ndarray:
        try:
            return self._get_q()
        except Exception as e:  # noqa: BLE001
            raise ActionError(f"读不到当前关节角：{e}") from None

    # ---------------------------------------------------------------- 查询
    def status(self) -> dict:
        with self._lock:
            plans = [dict(p) for p in sorted(self._plans.values(), key=lambda p: -p["id"])]
            return {"review": self.review, "sending": self._sending, "plan_dir": str(self.plan_dir),
                    "frame_hz": config.FRAME_HZ, "target": self.target, "can_send": self.can_send,
                    "real_robot": self.real_robot, "pose_source": self.pose_source,
                    # look 软限位（度），页面上标在输入框旁；超出的部分规划时会被截到限位（look.py）
                    "look_limits": {"yaw_deg": config.HEAD_YAW_LIMIT_DEG, "pitch_deg": config.HEAD_PITCH_LIMIT_DEG},
                    "plans": plans}

    def load(self, plan_id: int) -> dict:
        """完整计划（含全部帧），从文件读，所以页面上看到的就是文件里的内容。"""
        summary = self._get(plan_id)
        plan = json.loads(Path(summary["file"]).read_text(encoding="utf-8"))
        return {"summary": summary, "plan": plan}

    def _get(self, plan_id: int) -> dict:
        with self._lock:
            if plan_id not in self._plans:
                raise KeyError(f"没有编号 {plan_id} 的计划")
            return dict(self._plans[plan_id])

    # ---------------------------------------------------------------- 操作
    def set_review(self, enabled: bool) -> None:
        with self._lock:
            self.review = bool(enabled)
        log.info("下发前人工审核：%s", "开" if enabled else "关")

    def create_look(self, yaw_deg, pitch_deg, move_s=config.LOOK_DEFAULT_MOVE_S, hold_s=config.LOOK_DEFAULT_HOLD_S) -> dict:
        """生成一个 look 计划并存盘；审核关闭且能发送时直接开始发送。参数不合法抛 ValueError。"""
        with self._lock:
            if not self.review and self.can_send and self._sending is not None:
                raise ActionError(f"计划 #{self._sending} 还在发送，审核关闭时不能再生成（会立即发送）")
        q = self._read_q()
        plan = plan_look({s: float(q[s]) for s in ARM_SDK_SLOTS}, self._names, yaw_deg, pitch_deg, move_s, hold_s)
        with self._lock:
            plan_id = self._next_id
            self._next_id += 1
            self.plan_dir.mkdir(parents=True, exist_ok=True)
            path = self.plan_dir / f"{datetime.now():%Y%m%d-%H%M%S}_{plan_id:03d}_{plan['action']}.json"
            plan = {"id": plan_id, "created": datetime.now().isoformat(timespec="seconds"),
                    "start_pose_source": self.pose_source, **plan}
            write_plan_file(path, plan)
            summary = {
                "id": plan_id, "action": plan["action"], "created": plan["created"], "file": str(path),
                "sha256": sha256_of(path), "status": "pending", "request": plan["request"],
                "effective": plan["effective"], "warnings": plan["warnings"], "n_frames": plan["n_frames"],
                "duration_s": plan["duration_s"], "sent": 0, "release_frames": 0, "error": None,
                "sent_file": str(sent_log_path(path)),
            }
            self._plans[plan_id] = summary
            review = self.review
        log.info("计划 #%d 已生成：look %s → %d 帧，存于 %s", plan_id, plan["effective"], plan["n_frames"], path)
        if not review:
            if self.can_send:
                self._start(plan_id)
            else:
                log.info("计划 #%d：审核已关，但发送目标未启用（%s），停在待审核", plan_id, self.target)
        return self._get(plan_id)

    def approve(self, plan_id: int) -> dict:
        """人工确认：开始发送一个"待审核"的计划。"""
        if self._get(plan_id)["status"] != "pending":
            raise ActionError(f"计划 #{plan_id} 不是待审核状态，不能发送")
        self._start(plan_id)
        return self._get(plan_id)

    def reject(self, plan_id: int) -> dict:
        with self._lock:
            p = self._plans.get(plan_id)
            if p is None:
                raise KeyError(f"没有编号 {plan_id} 的计划")
            if p["status"] != "pending":
                raise ActionError(f"计划 #{plan_id} 不是待审核状态，不能拒绝")
            p["status"] = "rejected"
        log.info("计划 #%d 已拒绝", plan_id)
        return self._get(plan_id)

    def abort(self) -> None:
        """中止正在发送的计划：不再发计划里剩下的帧，改为 1 s 内把权重线性降到 0（见 _release_from）。"""
        self._abort.set()

    def wait(self, timeout: Optional[float] = None) -> None:
        """等发送线程结束（检查脚本用）。"""
        t = self._thread
        if t:
            t.join(timeout)

    def shutdown(self, timeout: float = 3.0) -> None:
        """程序退出前调用：正在发送的话先中止并完成平滑释放，再返回。"""
        if self._sending is not None:
            log.info("退出前中止计划 #%d，平滑释放权重", self._sending)
            self.abort()
            self.wait(timeout)

    # ---------------------------------------------------------------- 发送
    def _fail(self, plan_id: int, reason: str) -> None:
        with self._lock:
            self._plans[plan_id]["status"] = "failed"
            self._plans[plan_id]["error"] = reason
        log.warning("计划 #%d 发送前核对没通过：%s", plan_id, reason)
        raise ActionError(reason)

    def _start(self, plan_id: int) -> None:
        if not self.can_send:
            raise ActionError(f"发送目标未启用（{self.target}），计划 #{plan_id} 只能查看，不能发送")
        with self._lock:
            if self._sending is not None:
                raise ActionError(f"计划 #{self._sending} 还在发送，同一时间只能发一个")
            summary = dict(self._plans[plan_id])
        # ① 文件没被改过
        path = Path(summary["file"])
        if not path.is_file():
            self._fail(plan_id, f"计划文件不见了：{path}")
        if sha256_of(path) != summary["sha256"]:
            self._fail(plan_id, "计划文件在生成后被改过（sha256 不一致），请重新生成")
        plan = json.loads(path.read_text(encoding="utf-8"))
        # ② 起始姿势没变（读不到当前姿势时计划保持"待审核"，等状态恢复后可以再点发送）
        q = self._read_q()
        diffs = {s: abs(np.degrees(q[s] - plan["start_q"][str(s)])) for s in ARM_SDK_SLOTS}
        worst = max(diffs, key=diffs.get)
        if diffs[worst] > config.START_POSE_TOL_DEG:
            self._fail(plan_id, f"机器人姿势已经变了：{self._names.get(worst, worst)} 和计划起始姿势差 {diffs[worst]:.1f}° "
                                f"（允许 {config.START_POSE_TOL_DEG}°），请重新生成计划")
        # ③ 发送目标此刻安全（真机：状态新鲜、电机没报错）
        reason = self._check_safe() if self._check_safe else None
        if reason:
            raise ActionError(f"现在不能发送：{reason}")
        with self._lock:
            if self._sending is not None:      # 核对期间被别人抢先了
                raise ActionError(f"计划 #{self._sending} 还在发送，同一时间只能发一个")
            self._sending = plan_id
            self._plans[plan_id]["status"] = "sending"
            self._abort.clear()
        log.info("计划 #%d 开始发送：%d 帧，%.0f Hz", plan_id, len(plan["frames"]), config.FRAME_HZ)
        self._thread = threading.Thread(target=self._send, args=(plan_id, plan["frames"], sent_log_path(path)),
                                        name=f"send-plan-{plan_id}", daemon=True)
        self._thread.start()

    def _send(self, plan_id: int, frames: list[dict], log_path: Path) -> None:
        """
        发送线程：逐帧 deliver(frame["msg"])，每条实际发出的 LowCmd_ 同时追加写进发送记录 <计划名>.sent.jsonl。
        中止或出错时不直接停发，而是 _release_from() 平滑释放，保证最后发出去的一条权重是 0。
        """
        status = "done"
        clock = {"t0": time.perf_counter(), "next": time.perf_counter()}
        last_msg: Optional[dict] = None
        with open(log_path, "w", encoding="utf-8") as logf:
            try:
                for f in frames:
                    if self._abort.is_set():
                        status = "aborted"
                        break
                    reason = self._check_safe() if self._check_safe else None
                    if reason:                 # 真机安全检查没过：按中止处理，下面平滑释放
                        status = "aborted"
                        with self._lock:
                            self._plans[plan_id]["error"] = f"安全检查中止：{reason}"
                        log.warning("计划 #%d 安全检查中止：%s", plan_id, reason)
                        break
                    self._emit(logf, clock, "plan", f["seq"], f["phase"], f["msg"])
                    last_msg = f["msg"]
                    with self._lock:
                        self._plans[plan_id]["sent"] = f["seq"] + 1
            except Exception as e:  # noqa: BLE001
                status = "failed"
                with self._lock:
                    self._plans[plan_id]["error"] = f"发送中出错：{e}"
                log.exception("计划 #%d 发送中出错", plan_id)
            if status != "done" and last_msg is not None and last_msg["mode_pr"] > 0:
                n = self._release_from(logf, clock, last_msg)
                with self._lock:
                    self._plans[plan_id]["release_frames"] = n
        with self._lock:
            self._plans[plan_id]["status"] = status
            self._sending = None
            sent = self._plans[plan_id]["sent"]
        log.info("计划 #%d %s（发出计划帧 %d/%d），发送记录 %s", plan_id, STATUS_TEXT[status], sent, len(frames), log_path)

    def _emit(self, logf, clock: dict, source: str, seq: int, phase: str, msg: dict) -> None:
        """发出一条 LowCmd_，并把它原样写进发送记录；然后按 frame_period 等到下一帧的时刻。"""
        self._deliver(msg)
        now = time.perf_counter()
        logf.write(json.dumps({"source": source, "seq": seq, "phase": phase,
                               "t_send": round(now - clock["t0"], 4),
                               "wall": datetime.now().isoformat(timespec="milliseconds"),
                               "msg": msg}, ensure_ascii=False, separators=(",", ":")) + "\n")
        if self._period > 0:                   # 按墙上时钟每 frame_period 发一帧，不累积误差
            clock["next"] += self._period
            time.sleep(max(0.0, clock["next"] - time.perf_counter()))

    def _release_from(self, logf, clock: dict, last_msg: dict) -> int:
        """
        平滑释放（官方要求：不要把权重从 1 直接置 0，要在约 1 s 内线性降到 0，期间持续 100 Hz 发布）：
        以最后发出的那条消息为准，只把 mode_pr 从它的值线性降到 0，其余字段（各关节 q / kp / kd …）一律不变。
        这些帧不在审核过的计划里，但也全部写进发送记录（source = "abort_release"）。
        """
        n = max(1, round(config.RELEASE_S * config.FRAME_HZ))
        w0 = last_msg["mode_pr"] / 100.0
        log.info("平滑释放：权重 %.2f → 0，%d 帧", w0, n)
        for k in range(1, n + 1):
            msg = copy.deepcopy(last_msg)
            msg["mode_pr"] = int(max(0, min(100, round(w0 * (1 - k / n) * 100))))
            try:
                self._emit(logf, clock, "abort_release", k, "abort_release", msg)
            except Exception:  # noqa: BLE001
                log.exception("平滑释放第 %d 帧发送失败", k)
                return k - 1
        return n
