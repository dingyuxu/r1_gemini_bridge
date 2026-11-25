"""
Gemini Robotics-ER 2 的 Live（流式）模型客户端：经 Cloud Run 上的代理 er2-live-proxy 连接。

    本机  ──WebSocket──▶  Cloud Run: er2-live-proxy  ──▶  Gemini Live API
          握手带两个 header                                模型固定为 gemini-robotics-er-2-streaming-preview
            Authorization: Bearer <Google 身份令牌>   Cloud Run 用它做 IAM 校验（调用身份要有该服务的 roles/run.invoker）
            x-goog-api-key: <代理 token>              代理自己校验的共享 token，不是 Gemini API key

代理持有 Gemini API key 并固定模型（setup 里填什么模型都会被覆盖）；其余消息双向原样转发，就是 Live API 的 JSON 消息。
这个模型只输出文字，没有音频。服务端由另一边维护，这里只有客户端。

凭据（都不写进代码，也不进日志）:
    身份令牌     每次建连前现取（约 1 小时过期）：gcloud auth print-identity-token。
                 环境变量 ER2_PROXY_ACCOUNT 指定用哪个 gcloud 账号，留空 = gcloud 当前账号
    代理 token   环境变量 ER2_PROXY_TOKEN（只放环境变量，不写进 .env）

握手被拒（请求先过 Cloud Run 的 IAM 校验，通过了才到代理；两边都可能回 401，靠响应头区分）:
    HTTP 403                                        Cloud Run 拒的：没带身份令牌（实测），或这个身份没有调用权限（代理那边的说明）
    HTTP 401，带响应头 WWW-Authenticate: Bearer …   也是 Cloud Run 拒的：它校验不了这个身份令牌（实测：error="invalid_token"）
    HTTP 401，没有那个响应头                        代理拒的：代理 token 缺失或不对（实测：响应体是 missing or invalid x-goog-api-key）

用法:
    async with Er2LiveClient() as er:
        print(await er.ask("Reply with exactly one word: pong"))                  # 一问一答
        print(await er.ask("What is this?", image=jpg, mime_type="image/jpeg"))   # 带一张图
        await er.send_frame(jpg)                                                  # 按实时流推画面帧（最多 1 帧/秒）
        print(await er.ask("What do you see?", realtime=True))                    # 针对推过的画面提问
    同一个连接里可以接着问。要自己处理消息（如函数调用）：send(消息) 发任意 Live API 消息，receive() 逐条读到本轮结束。

协议上要注意的（和 Live API 文档里的通常情况不一样；代理那边实测过，2026-11-24 在本机对真实服务又核对了一遍）:
    - 回答文字在 serverContent.outputTranscription.text 里，不在 serverContent.modelTurn.parts 里
    - 服务端发来的都是二进制帧，内容是 UTF-8 的 JSON
    - 还会收到 sessionResumptionUpdate、serverContent.generationComplete、usageMetadata 等，不认识的一律忽略
    - 推完一帧马上提问，模型多半用不上那一帧（实测数字见 FRAME_SETTLE_S）→ ask(realtime=True) 会等到离最后一帧
      至少 FRAME_SETTLE_S 才发问题
    - 让模型回 JSON 时，回答常被包在 ```json 围栏里 → parse_json_answer() 去掉围栏再解析
    - 图片：PNG 和 JPEG 都能用（带图的一问、实时流推帧都实测过）

断线（单个连接最长 60 分钟，上游也可能更早关闭）:
    连接在一次调用中途被关闭 → 这次调用抛 Er2LiveClosed，带关闭码和原因（上游的关闭码原样传过来；
    代理自己发的是 1008 = 第一条消息不是合法的 setup、1011 = 连不上上游）；下一次调用自动重新建连。
    新连接是新会话，不记得之前的对话和画面。ask() 的默认方式是自成一体的一问，会自动重连重发一次；
    realtime 方式不重发（新会话没见过之前推的画面），由调用方重新推帧再问。

验证状态（2026-11-24）: checks/check_er2_live.py 的离线部分（本机假代理）和在线部分（真实服务）都通过：文字回 pong、
    同一连接记得上文、带图指点（PNG / JPEG）、推帧后提问、主动断开后重新建连。另外用 Mac 摄像头的真实画面（640 宽的
    JPEG）手动测过一次：实时流推帧和带图的一问，描述和指点都对。没有在真实服务上验证的：服务端或上游
    主动关闭连接之后的重连（只对照假代理验证过）、连接开到 60 分钟、身份没有调用权限时的 403、service account 的身份令牌。
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import ssl
import subprocess
import time
from typing import AsyncIterator, Callable, Optional

import certifi
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
from websockets.protocol import State

log = logging.getLogger("er2.live")

DEFAULT_URL = "wss://er2-live-proxy-1039591337951.us-central1.run.app"   # 环境变量 ER2_PROXY_URL 可覆盖；路径任意，服务端不看
OPEN_TIMEOUT_S = 20.0     # 握手最多等多久；发出 setup 后等 setupComplete 也用这个
TURN_TIMEOUT_S = 60.0     # 发出问题后，最多等多久收到本轮结束
GCLOUD_TIMEOUT_S = 30.0   # gcloud 取身份令牌最多等多久
# 推完一帧画面后至少隔多久再提问。2026-11-24 在真实服务上实测（画面里一个红色方块，让模型指出来）：
#   不隔、马上问    新会话里 10 次对 2 次；同一会话里换了画面，8 次对 4 次，错的 4 次里 3 次指的是上一帧方块的位置
#   隔 1.5 s 再问   18 次全对
# 0 到 1.5 s 之间没有测过；原因没有确认
FRAME_SETTLE_S = 1.5


class Er2LiveError(RuntimeError):
    """连不上、超时，或服务端的回复不对。"""


class Er2LiveAuthError(Er2LiveError):
    """凭据问题：取不到身份令牌、没有代理 token，或握手被拒（HTTP 401 / 403）。"""


class Er2LiveClosed(Er2LiveError):
    """连接在一次调用中途被关闭。code / reason = 关闭码和原因（没有收到关闭帧时 code 为 None）。"""

    def __init__(self, code: Optional[int], reason: str):
        super().__init__(f"连接被关闭（关闭码 {code}{'，' + reason if reason else ''}）")
        self.code, self.reason = code, reason


def fetch_identity_token() -> str:
    """用 gcloud 取一个 Google 身份令牌（阻塞，要放在线程里调用）。取不到抛 Er2LiveAuthError。"""
    account = os.getenv("ER2_PROXY_ACCOUNT", "").strip()
    cmd = ["gcloud", "auth", "print-identity-token"] + ([f"--account={account}"] if account else [])
    who = account or "gcloud 当前账号"
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=GCLOUD_TIMEOUT_S)
    except FileNotFoundError:
        raise Er2LiveAuthError("找不到 gcloud 命令，取不了身份令牌（先安装 Google Cloud SDK 并登录）") from None
    except subprocess.TimeoutExpired:
        raise Er2LiveAuthError(f"gcloud 取身份令牌 {GCLOUD_TIMEOUT_S:g} s 内没有返回（账号：{who}）") from None
    out = r.stdout.strip()
    if r.returncode != 0 or not out:
        lines = [ln.strip() for ln in r.stderr.splitlines() if ln.strip()]
        why = next((ln for ln in lines if ln.startswith("ERROR")), lines[-1] if lines else "没有输出")
        raise Er2LiveAuthError(f"gcloud 取身份令牌失败（账号：{who}）：{why[:240]}")
    return out.splitlines()[-1].strip()


def parse_json_answer(text: str):
    """
    模型按要求回 JSON 时，回答常被包在 ```json 围栏里：有围栏就取围栏里的内容，再按 JSON 解析。
    不是合法的 JSON 抛 Er2LiveError。
    """
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    try:
        return json.loads(fenced.group(1) if fenced else text)
    except ValueError:
        raise Er2LiveError(f"回答不是合法的 JSON：{text[:160]!r}") from None


def _setup_fields(extra: Optional[dict]) -> dict:
    """setup 消息的内容：只要文字输出，再并上调用方给的字段。模型不填——代理会固定成 ER2 的 Live 模型。"""
    setup = dict(extra or {})
    setup["generationConfig"] = {"responseModalities": ["TEXT"], **(setup.get("generationConfig") or {})}
    return setup


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def handshake_error(response) -> Er2LiveError:
    """握手被拒（服务端回的不是 101）→ 要抛的异常。谁拒的、怎么区分，见本文件开头“握手被拒”。
    voice_chat.py 用 SDK 连代理时握手被拒，也用它来解释。"""
    status = response.status_code
    which_account = "取令牌用哪个 gcloud 账号由 ER2_PROXY_ACCOUNT 决定"
    challenge = " ".join(response.headers.get_all("WWW-Authenticate"))
    if status == 401 and challenge.lower().startswith("bearer"):
        why = "：".join(re.findall(r'\berror(?:_description)?="([^"]{1,120})"', challenge))    # 服务端给的原因，不含令牌
        detail = f"（{why}）" if why else ""
        return Er2LiveAuthError(f"握手被拒（HTTP 401）：Cloud Run 校验不了这个身份令牌{detail}，请求没有到代理，"
                                f"和代理 token 无关。{which_account}")
    if status == 401:
        return Er2LiveAuthError("握手被拒（HTTP 401）：代理 token 不对（环境变量 ER2_PROXY_TOKEN）")
    if status == 403:
        return Er2LiveAuthError("握手被拒（HTTP 403）：Cloud Run 不接受这个身份令牌——过期了，或这个身份没有该服务的"
                                f"调用权限（roles/run.invoker）。{which_account}")
    return Er2LiveError(f"握手被拒（HTTP {status}）")


class Er2LiveClient:
    """一个到 er2-live-proxy 的 Live 会话；断了以后再用会自动重新建连（新会话）。用法见本文件开头。"""

    def __init__(self, *, url: Optional[str] = None, proxy_token: Optional[str] = None,
                 identity_token: Callable[[], str] = fetch_identity_token, setup: Optional[dict] = None,
                 frame_settle_s: float = FRAME_SETTLE_S):
        """
        url            : 代理地址；不给时用环境变量 ER2_PROXY_URL，再没有就用 DEFAULT_URL
        proxy_token    : 代理 token；不给时在建连那一刻读环境变量 ER2_PROXY_TOKEN
        identity_token : 取身份令牌的函数（阻塞的，会放到线程里调用）；每次建连调用一次
        setup          : 并进 setup 消息的额外字段（Live API 的 setup，如 systemInstruction、tools）
        frame_settle_s : 推完一帧后至少隔多久再提问（见 FRAME_SETTLE_S）
        """
        self.url = url or os.getenv("ER2_PROXY_URL", "").strip() or DEFAULT_URL
        self.frame_settle_s = frame_settle_s
        self.sessions = 0                          # 到现在一共建过几次连（每次是一个新会话）
        self._proxy_token = proxy_token
        self._identity_token = identity_token
        self._setup = setup
        self._ws: Optional[ClientConnection] = None
        self._connect_lock = asyncio.Lock()
        self._last_frame_at = float("-inf")        # 本会话最后一次推帧的时刻（单调时钟）

    async def __aenter__(self) -> "Er2LiveClient":
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    @property
    def connected(self) -> bool:
        return self._ws is not None and self._ws.state is State.OPEN

    # ---------------------------------------------------------------- 建连 / 断开
    async def connect(self) -> None:
        """
        建连：取身份令牌 → 握手 → 发 setup → 等 setupComplete。已经连着就什么都不做。
        凭据有问题抛 Er2LiveAuthError，连不上或 setup 没成功抛 Er2LiveError / Er2LiveClosed。
        """
        async with self._connect_lock:
            if self.connected:
                return
            self._ws = None
            proxy_token = self._proxy_token or os.getenv("ER2_PROXY_TOKEN", "").strip()
            if not proxy_token:
                raise Er2LiveAuthError("没有代理 token：设置环境变量 ER2_PROXY_TOKEN（取值方法见 README 的“ER2 Live”一节）")
            identity = await asyncio.to_thread(self._identity_token)
            try:
                ws = await connect(
                    self.url,
                    additional_headers={"Authorization": f"Bearer {identity}", "x-goog-api-key": proxy_token},
                    max_size=None, open_timeout=OPEN_TIMEOUT_S,
                    # python.org 版 Python 默认找不到根证书（同 gemini_client.py），所以指定 certifi
                    ssl=ssl.create_default_context(cafile=certifi.where()) if self.url.startswith("wss://") else None,
                )
            except InvalidStatus as e:
                raise handshake_error(e.response) from None
            except (OSError, asyncio.TimeoutError, InvalidHandshake) as e:
                raise Er2LiveError(f"连不上 {self.url}：{type(e).__name__}: {e}") from None
            try:
                await ws.send(json.dumps({"setup": _setup_fields(self._setup)}))
                first = json.loads(await asyncio.wait_for(ws.recv(), OPEN_TIMEOUT_S))
            except ConnectionClosed as e:
                raise self._lost(e) from None
            except (asyncio.TimeoutError, ValueError) as e:
                await ws.close()
                raise Er2LiveError(f"发出 setup 后没有收到 setupComplete（{type(e).__name__}）") from None
            if not (isinstance(first, dict) and "setupComplete" in first):
                await ws.close()
                raise Er2LiveError(f"setup 之后的第一条消息不是 setupComplete：{str(first)[:200]}")
            self._ws, self.sessions, self._last_frame_at = ws, self.sessions + 1, float("-inf")
            if self.sessions > 1:
                log.warning("ER2 Live 重新建连（第 %d 个会话）：新会话不记得之前的对话和画面", self.sessions)
            else:
                log.info("ER2 Live 已连接：%s", self.url)

    async def close(self) -> None:
        """断开。之后再调用 send / ask 会重新建连。"""
        ws, self._ws = self._ws, None
        if ws is not None:
            await ws.close()

    def _lost(self, e: Optional[ConnectionClosed] = None) -> Er2LiveClosed:
        """忘掉已经断开的连接（下次调用会重新建连），返回要抛的 Er2LiveClosed。"""
        ws, self._ws = self._ws, None
        frame = (e.rcvd or e.sent) if e is not None else None
        if frame is not None:
            return Er2LiveClosed(frame.code, frame.reason)
        return Er2LiveClosed(ws.close_code if ws is not None else None, (ws.close_reason or "") if ws is not None else "")

    # ---------------------------------------------------------------- 收发原始消息
    async def send(self, message: dict) -> None:
        """发一条 Live API 消息（JSON）。没连着就先建连；发的时候连接已断抛 Er2LiveClosed。"""
        await self.connect()
        try:
            await self._ws.send(json.dumps(message))
        except ConnectionClosed as e:
            raise self._lost(e) from None

    async def receive(self, timeout: float = TURN_TIMEOUT_S) -> AsyncIterator[dict]:
        """
        逐条交出服务端消息（dict），直到本轮结束（serverContent.turnComplete 那一条也会交出来）。要把一轮读完，
        否则剩下的消息会混进下一轮。timeout 秒内没等到本轮结束抛 Er2LiveError（并断开这个连接：迟到的回答
        会混进下一轮）；连接被关闭抛 Er2LiveClosed。
        """
        ws = self._ws
        if ws is None:
            raise Er2LiveError("还没有连接：先 connect() 或 send()")
        deadline = time.monotonic() + timeout
        while True:
            try:
                raw = await asyncio.wait_for(ws.recv(), max(deadline - time.monotonic(), 0.001))
            except asyncio.TimeoutError:
                await self.close()
                raise Er2LiveError(f"{timeout:g} s 内没有等到本轮结束（这个连接已断开，下次调用会重新建连）") from None
            except ConnectionClosed as e:
                raise self._lost(e) from None
            try:
                msg = json.loads(raw)          # 服务端发的是二进制帧，内容是 UTF-8 的 JSON；json.loads 直接认 bytes
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            yield msg
            if (msg.get("serverContent") or {}).get("turnComplete"):
                return

    # ---------------------------------------------------------------- 画面帧 / 提问
    async def send_frame(self, image: bytes, mime_type: str = "image/jpeg") -> None:
        """
        按实时流推一帧画面（realtimeInput.video）。官方文档：推帧本身不会让模型回答，视频输入限速 1 帧/秒。
        之后用 ask(..., realtime=True) 针对画面提问。
        """
        await self.send({"realtimeInput": {"video": {"mimeType": mime_type, "data": _b64(image)}}})
        self._last_frame_at = time.monotonic()

    async def ask(self, text: str, *, image: Optional[bytes] = None, mime_type: str = "image/jpeg",
                  realtime: bool = False, timeout: float = TURN_TIMEOUT_S) -> str:
        """
        问一句，返回模型的文字回答（没有用到函数调用时用；要处理函数调用请用 send / receive）。

        realtime=False（默认）  一轮完整的提问（clientContent）：可以带一张图，图在前、问题在后
        realtime=True           按实时流发问题（realtimeInput.text），针对之前 send_frame 推过的画面，不能带 image；
                                离最后一帧不到 frame_settle_s 时会先等够再发。只按调用这一刻的最后一帧算：等的时候
                                别的协程又推了帧，不再为它多等（按 1 帧/秒连续推时，那样会永远等不到），回答可能
                                用不上那一帧

        连接中途被关闭：默认方式自动重连重发一次；realtime 方式直接抛 Er2LiveClosed（见本文件开头“断线”）。
        """
        if realtime and image is not None:
            raise ValueError("realtime=True 时不能带 image：先用 send_frame 推画面")
        for attempt in (1, 2):
            try:
                if realtime:
                    if self._ws is not None and not self.connected:      # 空闲时已被关闭：之前推的画面不在新会话里
                        raise self._lost()
                    wait = self._last_frame_at + self.frame_settle_s - time.monotonic()
                    if wait > 0:
                        await asyncio.sleep(wait)
                    await self.send({"realtimeInput": {"text": text}})
                else:
                    parts: list[dict] = [{"text": text}]
                    if image is not None:
                        parts.insert(0, {"inlineData": {"mimeType": mime_type, "data": _b64(image)}})
                    await self.send({"clientContent": {"turns": [{"role": "user", "parts": parts}], "turnComplete": True}})
                chunks = []
                async for msg in self.receive(timeout):
                    piece = ((msg.get("serverContent") or {}).get("outputTranscription") or {}).get("text")
                    if piece:
                        chunks.append(piece)
                return "".join(chunks).strip()
            except Er2LiveClosed as e:
                if realtime or attempt == 2:
                    raise
                log.warning("ER2 Live %s；重新建连后重发这一问", e)
        raise AssertionError("unreachable")
