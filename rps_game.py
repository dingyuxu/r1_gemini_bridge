"""
石头剪刀布：人在相机前出拳，R1 手上的 Revo 2 灵巧手马上出能赢的那个。全程在本机算，不经过 Gemini。

    DEVICE=mac   Mac 摄像头  ──┐
    DEVICE=r1    R1 前置相机 ──┴─▶ 手势识别 ──────────────▶ 出拳逻辑 ──────────▶ robot_view (/api/hand) 或直连 Revo 2
                                   ingestion/gesture          RpsGame（本文件）      仿真：8010 网页 3D 渲染
                                   MediaPipe，一帧 3～8 ms     人出什么 → 出克它的     真机：下发 Revo 2 + 8010 孪生同步

和 voice_chat.py 一样复用 robot_view（默认 http://127.0.0.1:8010）：
    - robot_view 开着时：把出拳发给 robot_view 的 /api/hand（本机 HTTP < 1 ms）。
      robot_view 在 DEVICE=mac 时只在 8010 网页 3D 里驱动灵巧手（不碰真手）；
      在 DEVICE=r1 且接了 Revo 2 时同时下发给真手并在 8010 孪生里渲染。
    - robot_view 没开时：DEVICE=r1 退回到直连本机 Revo 2（model_output/hand）；DEVICE=mac 仅终端打印。

玩法（规则在 RpsGame 里，可调的数字在下面）:
    - 灵巧手平时摆着预备姿势（四指半握，READY）。人晃着拳头数"石头、剪刀、布"的时候它不动
    - 人出剪刀 / 布：连续 CONFIRM_FRAMES 帧认成同一个就出（30 fps 时比第一帧晚约 33 ms）
    - 人出石头：拳头要停住 ROCK_STILL_S 秒才算，不然数拍子的拳头也会被当成石头
    - 出完一直摆着；人把手收回去 HOLD_S 秒后回到预备姿势，等下一轮。人中途换手势，它跟着换
    - 同一拳最多摆 MAX_SHOW_S 秒就先收回预备姿势（不让手指长时间顶在行程尽头），人收手或换手势之后再出
    - 它永远出赢的那个（BEATS）

只动灵巧手，不动手臂（手臂动作走 robot_view 原有的 /review 或 tool call）。

用法（在仓库根目录；要装的东西和灵巧手的准备见 README 第 7 节）:
    终端 1：DEVICE=mac .venv/bin/python -m robot_view    打开 http://127.0.0.1:8010/（3D 视图 + /review 审核）
    终端 2：DEVICE=mac .venv/bin/python rps_game.py      对着 Mac 摄像头出拳，8010 网页里的 R1 灵巧手实时回应
    纯终端：DEVICE=mac .venv/bin/python rps_game.py --no-hand
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import signal
from collections import Counter
from typing import Optional

import cv2
import httpx
import numpy as np
from dotenv import load_dotenv

load_dotenv(".env")
from dds_compat import warm_up_dds_types  # noqa: E402
from ingestion.camera import CameraSource  # noqa: E402
from ingestion.camera.mac import MacCameraSource  # noqa: E402
from ingestion.camera.r1 import R1CameraSource  # noqa: E402
from ingestion.gesture import PAPER, ROCK, SCISSORS, GestureRecognizer, HandObservation  # noqa: E402
from ingestion.gesture import config as gesture_config  # noqa: E402
from model_output.actions import config as actions_config  # noqa: E402
from model_output.hand import Revo2Error, Revo2Hand  # noqa: E402
from model_output.hand import config as hand_config  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s.%(msecs)03d %(message)s", datefmt="%H:%M:%S")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("rps")

# ---- 设备（和 voice_chat.py / robot_view 用同一个开关：.env 里的 DEVICE；命令前面写 DEVICE=mac 可以临时覆盖）----
DEVICE = os.getenv("DEVICE", "mac").lower()
if DEVICE not in ("mac", "r1"):
    raise SystemExit(f".env 里 DEVICE 只能是 mac 或 r1（当前 {DEVICE!r}）")
ROBOT_IFACE = os.getenv("ROBOT_IFACE", "eth0")

# ---- 出拳规则 ----
BEATS = {ROCK: PAPER, PAPER: SCISSORS, SCISSORS: ROCK}   # 人出左边的，灵巧手出右边的（右边赢左边）
READY = "ready"         # 预备姿势：四指半握，到石头/剪刀/布每根手指最多走半程；且不顶限位
CONFIRM_FRAMES = 2      # 剪刀 / 布：连续这么多帧认成同一个才出
ROCK_STILL_S = 0.35     # 石头：拳头停住这么久才算出了石头（数拍子的拳头在动，不算）
STILL_RADIUS = 0.25     # "停住" = 手腕离开原地不超过这么多个手掌长度（手腕到中指根）
HOLD_S = 1.5            # 看不到人在出拳之后，灵巧手出的拳再摆这么久才回到预备姿势
MAX_SHOW_S = 10.0       # 同一拳最多连续摆这么久就先收回预备姿势（防止手指长时间顶在行程尽头）

# ---- 主循环 ----
R1_CAPTURE_FPS = 30.0   # DEVICE=r1：向 R1 要截图的频率。一次 RPC 实测约 40 ms，所以实际约 25 fps
POLL_S = 0.002          # 隔多久看一次相机有没有新的一帧
NO_FRAME_WARN_S = 5.0   # 启动这么久还没有画面，打一条警告
STATS_FRAMES = 90       # 处理满这么多帧时打印一次相机帧率和识别耗时

LABEL = {ROCK: "✊ 石头", SCISSORS: "✌️ 剪刀", PAPER: "✋ 布", "ready": "预备姿势"}
NO_HAND, UNKNOWN = "没有手", "有手但不是石头剪刀布"   # 不连真手时每秒汇报用的另外两种情况


class RpsGame:
    """
    出拳逻辑。每帧调一次 update(这一帧看到的手, 现在的时刻)，返回灵巧手要换成的手势；不用换返回 None。
    不碰硬件，也不自己看时钟，所以可以离线测（checks/check_rps.py）。
    """

    def __init__(self) -> None:
        self.shown = READY                      # 灵巧手现在摆的手势
        self.human: Optional[str] = None        # 人现在出的拳（已经确认的）；没在出拳 = None
        self.answering: Optional[str] = None    # 灵巧手现在在应人的哪一拳；没在应（预备姿势 / 摆太久收回了）= None
        self.since = 0.0                        # 这一拳最早是哪一刻看到的（剪刀 / 布：第一帧；石头：拳头停住的那一刻）
        self._candidate: Optional[str] = None   # 剪刀 / 布：正在数帧的手势
        self._count = 0                         # 它已经连续出现了几帧
        self._candidate_t = 0.0                 # 它第一帧的时刻
        self._anchor: Optional[tuple[float, float, float]] = None   # 石头：拳头停在哪 (x, y)、从哪一刻起
        self._last_throw = float("-inf")        # 最近一次看到人在出拳的时刻
        self._shown_since = 0.0                 # 灵巧手从哪一刻起摆着现在这一拳
        self._expired: Optional[str] = None     # 摆满 MAX_SHOW_S 被收回的那一拳；人收手或换手势之前不再出它

    def update(self, obs: Optional[HandObservation], now: float) -> Optional[str]:
        self.human = self._human_throw(obs, now)
        answering = None
        if self.human:
            self._last_throw = now
            want = BEATS[self.human]
            if want == self._expired:
                want = READY                    # 这一拳摆太久、收回过了，人还举着同一个手势：不再出
            else:
                self._expired = None            # 人换了手势
                answering = self.human
        elif now - self._last_throw >= HOLD_S:
            want = READY
            self._expired = None                # 人收手了
        else:
            return None                         # 人刚收手 / 一两帧没认出来：先摆着
        if answering and want != READY and want == self.shown and now - self._shown_since > MAX_SHOW_S:
            self._expired, want, answering = want, READY, None   # 摆满 MAX_SHOW_S：收回
        self.answering = answering
        if want == self.shown:
            return None
        self.shown, self._shown_since = want, now
        return want

    def _human_throw(self, obs: Optional[HandObservation], now: float) -> Optional[str]:
        """这一帧人算不算在出拳：出的什么 / None。"""
        gesture = obs.gesture if obs else None
        if gesture == ROCK:
            self._candidate = None
            if self._anchor is None or (math.hypot(obs.x - self._anchor[0], obs.y - self._anchor[1])
                                        > STILL_RADIUS * obs.size):
                self._anchor = (obs.x, obs.y, now)
            if now - self._anchor[2] < ROCK_STILL_S:
                return None
            self.since = self._anchor[2]
            return ROCK
        self._anchor = None
        if gesture is None:
            self._candidate = None
            return None
        if gesture != self._candidate:
            self._candidate, self._count, self._candidate_t = gesture, 0, now
        self._count += 1
        if self._count < CONFIRM_FRAMES:
            return None
        self.since = self._candidate_t
        return gesture


# MediaPipe 21 关键点连线（推给 8010 摄像头小窗叠加显示用）
_HAND_EDGES = (
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20), (0, 17),
)


def _annotate_preview(jpeg: bytes, landmarks: tuple[tuple[float, float], ...],
                      roi: tuple[float, float, float, float]) -> bytes:
    """在摄像头帧上画 ROI 框和手部骨架，供 8010 右下角小窗展示（在后台线程里跑，不阻塞识别）。"""
    if not landmarks and roi == (0.0, 0.0, 1.0, 1.0):
        return jpeg
    img = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        return jpeg
    h, w = img.shape[:2]
    if roi != (0.0, 0.0, 1.0, 1.0):
        x0, y0, x1, y1 = roi
        cv2.rectangle(img, (int(x0 * w), int(y0 * h)), (int(x1 * w), int(y1 * h)), (245, 196, 81), 2)
    if len(landmarks) == 21:
        pts = [(int(x * w), int(y * h)) for x, y in landmarks]
        for a, b in _HAND_EDGES:
            cv2.line(img, pts[a], pts[b], (79, 140, 255), 2, cv2.LINE_AA)
        for i, pt in enumerate(pts):
            color = (34, 197, 94) if i in (4, 8, 12, 16, 20) else (230, 232, 238)
            cv2.circle(img, pt, 4 if i in (4, 8, 12, 16, 20) else 3, color, -1, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 75])
    return buf.tobytes() if ok else jpeg


class RobotViewHand:
    """经 robot_view 的 /api/hand 控制灵巧手，并后台推摄像头预览帧给 8010 右下角小窗。"""

    def __init__(self, base_url: str = actions_config.ROBOT_VIEW_URL) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = httpx.AsyncClient(base_url=self.base_url, timeout=1.5)
        self.connected_real = False
        self._last_push = 0.0
        self._push_task: Optional[asyncio.Task] = None

    async def open(self) -> Optional[str]:
        """探测 robot_view 是否在线；连不上返回 None。"""
        try:
            r = await self._http.get("/api/hand")
            if r.status_code != 200:
                await self._http.aclose()
                return None
            st = r.json()
            self.connected_real = bool(st.get("connected"))
            kind = "Revo 2 真手 + 3D 孪生" if self.connected_real else "3D 仿真渲染（不下发真手）"
            return f"robot_view ({self.base_url}) · {kind}"
        except Exception:  # noqa: BLE001
            await self._http.aclose()
            return None

    async def show(self, gesture: str, speed: Optional[int] = None, *,
                   human: Optional[str] = None, latency_ms: Optional[float] = None) -> None:
        body: dict = {"gesture": gesture, "human": human, "latency_ms": latency_ms}
        if speed is not None:
            body["speed"] = speed
        try:
            r = await self._http.post("/api/hand", json=body)
        except Exception as e:  # noqa: BLE001
            log.warning("⚠️  %s 没发出去（robot_view 没回应）：%r", gesture, e)
            return
        if r.status_code != 200:
            # 502 = robot_view 发给真手失败（它和灵巧手的连接断了等），手没有动
            log.warning("⚠️  %s 没发成功：robot_view 返回 %d %s", gesture, r.status_code, r.text[:200])

    def push_frame(self, frame: bytes, obs: Optional[HandObservation], now: float) -> None:
        """非阻塞推摄像头画面给 8010 小窗（约 15 fps，上一帧还没发完就跳过，绝不拖慢识别）。"""
        if now - self._last_push < 0.066:
            return
        if self._push_task is not None and not self._push_task.done():
            return
        self._last_push = now
        landmarks = obs.landmarks if obs else ()

        async def _send() -> None:
            try:
                jpg = await asyncio.to_thread(_annotate_preview, frame, landmarks, gesture_config.ROI)
                await self._http.post("/api/hand/frame", content=jpg, headers={"Content-Type": "image/jpeg"})
            except Exception:  # noqa: BLE001
                pass

        self._push_task = asyncio.create_task(_send())

    async def park(self) -> bool:
        await self.show(hand_config.PARK, hand_config.SAFE_SPEED)
        return True

    async def close(self) -> None:
        if self._push_task is not None and not self._push_task.done():
            self._push_task.cancel()
        await self._http.aclose()


async def play(cam: CameraSource, recognizer: GestureRecognizer, hand: Optional[Revo2Hand | RobotViewHand],
               *, verbose_frames: bool = False) -> None:
    """
    主循环，跑到任务被取消为止：相机每出一帧新画面 → 识别 → 出拳逻辑 → 手势变了就发给灵巧手。
    相机只留最新一帧（latest_jpeg），这里每 POLL_S 看一次，同一帧不重复处理。
    出拳用全速（hand.show 的默认速度），收回预备姿势用 SAFE_SPEED。
    hand=None 或 verbose_frames=True 时，每秒额外汇报一行这一秒里各帧认成了什么（👀）。
    """
    loop = asyncio.get_running_loop()
    game = RpsGame()
    started = loop.time()
    last: Optional[bytes] = None
    frames, first_frame_t, recognize_s = 0, 0.0, 0.0
    warned = False
    show_seen = verbose_frames or hand is None
    seen: Counter = Counter()
    seen_t, seen_idle = started, False
    while True:
        frame = cam.latest_jpeg()
        if frame is None or frame is last:
            if last is None and not warned and loop.time() - started > NO_FRAME_WARN_S:
                warned = True
                log.warning("⚠️  %.0f 秒了还没有画面：相机没打开？（Mac：给终端相机权限、核对 MAC_CAMERA_INDEX；"
                            "R1：核对 ROBOT_IFACE、机器人连上了没有。没连机器人想用 Mac 摄像头：命令前面加 DEVICE=mac）",
                            NO_FRAME_WARN_S)
            await asyncio.sleep(POLL_S)
            continue
        last = frame
        now = loop.time()
        obs = recognizer.recognize(frame)
        recognize_s += loop.time() - now
        before = game.answering
        pose = game.update(obs, now)
        latency_ms = (loop.time() - game.since) * 1000 if (game.answering and game.answering != before) else None
        if pose and hand:
            spd = None if game.answering else hand_config.SAFE_SPEED
            if isinstance(hand, RobotViewHand):
                await hand.show(pose, spd, human=game.answering, latency_ms=latency_ms)
            else:
                await hand.show(pose, spd)
        if isinstance(hand, RobotViewHand):
            hand.push_frame(frame, obs, now)
        if game.answering and game.answering != before:
            log.info("你出 %s → 我出 %s（%.0f ms）", LABEL[game.answering], LABEL[BEATS[game.answering]],
                     (loop.time() - game.since) * 1000)
        elif pose:
            log.info("↩️  回到%s，等下一轮", LABEL[pose])
        if show_seen:
            seen[NO_HAND if obs is None else LABEL.get(obs.gesture, UNKNOWN)] += 1
            if now - seen_t >= 1.0:
                idle = set(seen) == {NO_HAND}
                if not (idle and seen_idle):
                    log.info("👀 %s", "画面里没有手" if idle else "，".join(f"{k} {n} 帧" for k, n in seen.most_common()))
                seen_t, seen_idle = now, idle
                seen.clear()
        frames += 1
        if frames == 1:
            first_frame_t = now
            log.info("📷 相机有画面了")
        elif frames == STATS_FRAMES:
            log.info("📷 相机 %.0f fps，识别一帧 %.1f ms", (frames - 1) / (now - first_frame_t),
                     recognize_s / frames * 1000)


async def _connect_hand(use_hand: bool) -> Optional[Revo2Hand | RobotViewHand]:
    if not use_hand:
        log.info("--no-hand：不连灵巧手 / robot_view，只打印")
        return None
    # 优先走 robot_view（和 voice_chat.py 一致，3D 视图 + 真机下发都在 8010 里）
    rv = RobotViewHand()
    info = await rv.open()
    if info:
        log.info("🖐  已连上 %s", info)
        if DEVICE == "r1" and not rv.connected_real:
            log.warning("⚠️  DEVICE=r1，但 robot_view 没有连着真的灵巧手：只有 8010 网页里的手会动，真手不会动。"
                        "看 robot_view 的启动日志里\"没连上 Revo 2 灵巧手\"那一行的原因（robot_view 也要用 DEVICE=r1 启动）")
        return rv
    # robot_view 没开：DEVICE=r1 时退回直连本机 Revo 2；DEVICE=mac 时仅终端打印
    if DEVICE == "r1":
        direct = Revo2Hand()
        try:
            log.info("🖐  robot_view 未运行，直连灵巧手：%s", await direct.open())
            return direct
        except Revo2Error as e:
            raise SystemExit(f"❌ {e}") from None
    log.info("ℹ️  未检测到 robot_view（%s），仅终端打印；要在 3D 网页看请先启动：DEVICE=mac .venv/bin/python -m robot_view",
             actions_config.ROBOT_VIEW_URL)
    return None


async def run(use_hand: bool) -> None:
    recognizer = GestureRecognizer()            # 先建它：模型下载不了时还没碰灵巧手
    hand = await _connect_hand(use_hand)
    cam: CameraSource = (R1CameraSource(ROBOT_IFACE, capture_fps=R1_CAPTURE_FPS) if DEVICE == "r1"
                         else MacCameraSource())
    try:
        if hand:
            await hand.show(READY, hand_config.SAFE_SPEED)   # 慢速摆到预备姿势
        cam.start()
        log.info("✅ 开始（相机：%s）。对着相机出拳，Ctrl-C 退出", DEVICE)
        verbose = hand is None or (isinstance(hand, RobotViewHand) and not hand.connected_real)
        await play(cam, recognizer, hand, verbose_frames=verbose)
    finally:
        cam.stop()
        recognizer.close()
        if hand:
            log.info("⏹  停下：手慢速张开后断开")
            try:
                if not await hand.park():
                    log.warning("⚠️  %.0f 秒内手没有张开到位（被挡住了？）", hand_config.PARK_TIMEOUT_S)
            finally:
                await hand.close()


def _interrupt(signum, frame) -> None:
    raise KeyboardInterrupt


def main() -> None:
    parser = argparse.ArgumentParser(description="石头剪刀布：人出拳，Revo 2 灵巧手出能赢的那个")
    parser.add_argument("--no-hand", action="store_true", help="不连灵巧手 / robot_view，只打印认出的手势和它会出什么")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, _interrupt)   # 被 kill 和 Ctrl-C 走同一条路：先停放灵巧手再退出
    warm_up_dds_types()   # 同 voice_chat.py：在任何线程之前预热 DDS 消息类型（DEVICE=mac 时无害）
    try:
        asyncio.run(run(use_hand=not args.no_hand))
    except KeyboardInterrupt:
        print("\n👋 bye")


if __name__ == "__main__":
    main()
