"""检查 ER2 Live 客户端（er2_live_client.py），两部分：
  1) 离线：在本机起一个假代理，按 er2-live-proxy 的行为回消息（握手校验两个 header、消息全是二进制帧、回答在
     outputTranscription 里、夹着不认识的消息、JSON 回答带 ``` 围栏），验证客户端：
       一问一答 / setup 的内容 / 带图 / 实时流推帧后留出间隔再提问 / 断线后重新建连（每次重新取身份令牌）/
       超时 / 握手被拒（403、Cloud Run 的 401、代理的 401）和缺凭据时的报错 / 取身份令牌的 gcloud 命令 /
       凭据不出现在日志和报错里
  2) 在线：真的连 Cloud Run 上的 er2-live-proxy（需要环境变量 ER2_PROXY_TOKEN，以及有调用权限的 gcloud 登录）：
       文字回 pong / 同一连接记得上文 / 一轮里实际收到哪些消息 / 图片指点（PNG、JPEG）/ 实时流推帧后提问 /
       断开后重新建连；--image 再用一张真实图片问一句
用法（在仓库根目录）:
    .venv/bin/python -m checks.check_er2_live              # 离线 + 在线
    .venv/bin/python -m checks.check_er2_live --offline    # 只跑离线，不需要凭据
    .venv/bin/python -m checks.check_er2_live --image <某张 JPEG / PNG>
全部通过时最后一行是"✅ 全部通过"，退出码 0；否则对应那条打 ❌，退出码 1（在线部分因为缺凭据没跑成也算没过）。
"""
import argparse
import asyncio
import base64
import http
import json
import logging
import os
import subprocess
import sys
import time

import cv2
import numpy as np
from dotenv import load_dotenv
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

import er2_live_client as er2
from er2_live_client import Er2LiveAuthError, Er2LiveClient, Er2LiveClosed, Er2LiveError, parse_json_answer

failed = 0
PONG = "Reply with exactly one word: pong"
POINT = ('Point to the red square. Answer only with JSON: [{"point": [y, x], "label": "red square"}], '
         "with y and x normalized to 0-1000.")
FAKE_IDENTITY = "fake-identity-token-0123456789"
FAKE_PROXY_TOKEN = "fake-proxy-token-abcdefghij"
UNVERIFIABLE_IDENTITY = "identity-cloud-run-cannot-verify"
FENCED = '```json\n[{"point": [500, 250], "label": "red square"}]\n```'


def check(desc: str, ok: bool, detail: str = "") -> None:
    global failed
    failed += not ok
    print(f"  {'✅' if ok else '❌'} {desc}" + (f"  —— {detail}" if detail else ""))


def is_pong(answer: str) -> bool:
    return answer.strip().strip(".!").lower() == "pong"


# ====================================================================== 离线：本机假代理
class FakeProxy:
    """按 er2-live-proxy 的行为回消息的假代理（行为来自代理那边的实测记录，见 er2_live_client.py 开头）。"""

    def __init__(self) -> None:
        self.setups: list[dict] = []       # 每个连接的 setup 内容
        self.received: list[dict] = []     # setup 之后客户端发来的全部消息
        self.gaps: list[float] = []        # 每次实时流提问离上一帧多久（秒）
        self.drop_next = False             # True = 下一个问题不回答，直接以 1011 关闭连接（只生效一次）
        self._conns: set = set()
        self._last_frame_at = 0.0

    def process_request(self, connection, request):
        # 和真实服务一样分两层：先是 Cloud Run 校验身份令牌，通过了才轮到代理校验代理 token
        auth = request.headers.get("Authorization")
        if auth == f"Bearer {UNVERIFIABLE_IDENTITY}":     # Cloud Run 校验不了的令牌：在真实服务上实测，回的是 401 + 这个响应头
            response = connection.respond(http.HTTPStatus.UNAUTHORIZED, "Unauthorized\n")
            response.headers["WWW-Authenticate"] = ('Bearer error="invalid_token" '
                                                    'error_description="The access token could not be verified"')
            return response
        if auth != f"Bearer {FAKE_IDENTITY}":
            return connection.respond(http.HTTPStatus.FORBIDDEN, "Forbidden\n")
        if request.headers.get("x-goog-api-key") != FAKE_PROXY_TOKEN:
            return connection.respond(http.HTTPStatus.UNAUTHORIZED, "Unauthorized\n")
        return None

    async def handler(self, ws) -> None:
        self._conns.add(ws)
        try:
            first = json.loads(await ws.recv())
            if not (isinstance(first, dict) and "setup" in first):
                await ws.close(1008, "first message must be setup")
                return
            self.setups.append(first["setup"])
            await self._send(ws, {"setupComplete": {}})
            async for raw in ws:
                await self._on_message(ws, json.loads(raw))
        except ConnectionClosed:
            pass
        finally:
            self._conns.discard(ws)

    async def _on_message(self, ws, msg: dict) -> None:
        self.received.append(msg)
        realtime = msg.get("realtimeInput") or {}
        if "video" in realtime:                       # 推帧不触发回答
            self._last_frame_at = time.monotonic()
            return
        if "text" in realtime:
            self.gaps.append(time.monotonic() - self._last_frame_at)
            question = realtime["text"]
        elif (msg.get("clientContent") or {}).get("turnComplete"):
            question = " ".join(p["text"] for p in msg["clientContent"]["turns"][-1]["parts"] if "text" in p)
        else:
            return
        if self.drop_next:
            self.drop_next = False
            await ws.close(1011, "upstream connect failed")
            return
        if "silent" in question:                      # 不回答（测超时）
            return
        answer = "pong" if "pong" in question else FENCED if "JSON" in question else "echo: " + question
        half = len(answer) // 2
        for reply in ({"sessionResumptionUpdate": {}},
                      {"serverContent": {"modelTurn": {"parts": [{"text": "not the answer", "thought": True}]}}},
                      {"serverContent": {"outputTranscription": {"text": answer[:half]}}},
                      {"serverContent": {"outputTranscription": {"text": answer[half:]}}},
                      {"serverContent": {"generationComplete": True}},
                      {"serverContent": {"turnComplete": True}, "usageMetadata": {"totalTokenCount": 1}}):
            await self._send(ws, reply)

    @staticmethod
    async def _send(ws, obj: dict) -> None:
        await ws.send(json.dumps(obj).encode("utf-8"))          # bytes → 二进制帧

    async def close_all(self, code: int, reason: str) -> None:
        for ws in list(self._conns):
            await ws.close(code, reason)
        await asyncio.sleep(0.1)                                 # 等客户端收到关闭帧


class _Collector(logging.Handler):
    def __init__(self, out: list[str]) -> None:
        super().__init__()
        self.out = out

    def emit(self, record: logging.LogRecord) -> None:
        self.out.append(record.getMessage())


async def offline() -> None:
    proxy = FakeProxy()
    seen: list[str] = []                    # 日志和报错的原文：最后查里面有没有凭据
    lg = logging.getLogger("er2.live")
    collector, old_level, old_propagate = _Collector(seen), lg.level, lg.propagate
    lg.addHandler(collector)
    lg.setLevel(logging.DEBUG)
    lg.propagate = False
    fetched = 0

    def identity() -> str:
        nonlocal fetched
        fetched += 1
        return FAKE_IDENTITY

    async def error_of(exc, coro) -> str:
        """等 coro 抛 exc：返回"类型名: 报错原文"；没抛返回空串。"""
        try:
            await coro
        except exc as e:
            seen.append(str(e))
            return f"{type(e).__name__}: {e}"
        return ""

    try:
        async with serve(proxy.handler, "127.0.0.1", 0, process_request=proxy.process_request) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            er = Er2LiveClient(url=url, proxy_token=FAKE_PROXY_TOKEN, identity_token=identity, frame_settle_s=0.3,
                               setup={"systemInstruction": {"parts": [{"text": "You are a robot."}]},
                                      "generationConfig": {"thinkingConfig": {"thinkingLevel": "LOW"}}})
            a = await er.ask(PONG)
            check("一问一答：二进制帧能解码，回答从 outputTranscription 的两段拼出来，不认识的消息和 modelTurn 里的文字不混进来",
                  a == "pong" and er.sessions == 1 and fetched == 1, repr(a))
            s = proxy.setups[0]
            check("setup：只要文字输出，调用方给的字段并进去（generationConfig 里的也保留），不填模型",
                  s.get("generationConfig") == {"responseModalities": ["TEXT"], "thinkingConfig": {"thinkingLevel": "LOW"}}
                  and s.get("systemInstruction") == {"parts": [{"text": "You are a robot."}]} and "model" not in s)

            img = b"\x89PNG-not-a-real-image"
            a = await er.ask(POINT, image=img, mime_type="image/png")
            sent = proxy.received[-1].get("clientContent") or {}
            check("带图的一问：一轮 clientContent，图（base64）在前、问题在后；回答带 ``` 围栏，去掉后解析成 JSON",
                  sent == {"turns": [{"role": "user", "parts": [
                      {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(img).decode()}}, {"text": POINT}]}],
                      "turnComplete": True}
                  and a.startswith("```") and parse_json_answer(a) == [{"point": [500, 250], "label": "red square"}])

            await er.send_frame(b"jpeg-bytes")
            a = await er.ask(PONG, realtime=True)
            check("实时流：推帧（realtimeInput.video）后提问（realtimeInput.text），问题离那一帧至少 0.3 s 才发出",
                  proxy.received[-2] == {"realtimeInput": {"video": {"mimeType": "image/jpeg",
                                                                     "data": base64.b64encode(b"jpeg-bytes").decode()}}}
                  and proxy.received[-1] == {"realtimeInput": {"text": PONG}} and a == "pong" and proxy.gaps[-1] >= 0.25,
                  f"间隔 {proxy.gaps[-1]:.2f} s")

            n = er.sessions
            proxy.drop_next = True
            a = await er.ask(PONG)
            check("一问中途连接被关闭（1011）：自动重新建连并重发一次，新连接重新取了身份令牌、重新发了 setup",
                  a == "pong" and er.sessions == n + 1 and fetched == n + 1 and len(proxy.setups) == n + 1)

            n = er.sessions
            proxy.drop_next = True
            await er.send_frame(b"jpeg-bytes")
            err = await error_of(Er2LiveClosed, er.ask(PONG, realtime=True))
            check("实时流提问中途连接被关闭：不重发，抛 Er2LiveClosed，带关闭码和原因",
                  "1011" in err and "upstream connect failed" in err and er.sessions == n, err or "没有报错")
            await er.send_frame(b"jpeg-bytes")
            a = await er.ask(PONG, realtime=True)
            check("之后再推帧、提问：自动重新建连", a == "pong" and er.sessions == n + 1)

            n = er.sessions
            await proxy.close_all(1000, "session expired")
            a = await er.ask(PONG)
            check("空闲时被服务端关闭：下一问自动重新建连", a == "pong" and er.sessions == n + 1)
            await proxy.close_all(1000, "session expired")
            err = await error_of(Er2LiveClosed, er.ask(PONG, realtime=True))
            check("空闲时被关闭后直接按实时流提问：抛 Er2LiveClosed（之前推的画面不在新会话里），不悄悄换会话",
                  "1000" in err and "session expired" in err and er.sessions == n + 1, err or "没有报错")

            n = er.sessions
            err = await error_of(Er2LiveError, er.ask("stay silent", timeout=0.5))
            a = await er.ask(PONG)
            check("超时：0.5 s 内没等到本轮结束 → 抛 Er2LiveError 并断开这个连接；下一问在新连接上正常",
                  err.startswith("Er2LiveError:") and a == "pong" and er.sessions == n + 2, err or "没有报错")
            check("每次建连都重新取一次身份令牌", fetched == er.sessions, f"取了 {fetched} 次，建连 {er.sessions} 次")
            await er.close()

            e403 = await error_of(Er2LiveAuthError, Er2LiveClient(url=url, proxy_token=FAKE_PROXY_TOKEN,
                                                                  identity_token=lambda: "wrong-identity").ask(PONG))
            e401 = await error_of(Er2LiveAuthError, Er2LiveClient(url=url, proxy_token="wrong-proxy-token",
                                                                  identity_token=identity).ask(PONG))
            check("握手被拒：这个身份没有调用权限 → 报 HTTP 403；代理 token 不对 → 报 HTTP 401、指明是 ER2_PROXY_TOKEN",
                  "403" in e403 and "401" in e401 and "ER2_PROXY_TOKEN" in e401,
                  f"{e403 or '没有报错'} ｜ {e401 or '没有报错'}")
            e401_id = await error_of(Er2LiveAuthError, Er2LiveClient(
                url=url, proxy_token="wrong-proxy-token", identity_token=lambda: UNVERIFIABLE_IDENTITY).ask(PONG))
            check("握手被拒：Cloud Run 校验不了身份令牌（HTTP 401 + WWW-Authenticate: Bearer，真实服务上实测到的回复）→ "
                  "报的是身份令牌、带上服务端给的原因，不说成代理 token 不对",
                  "401" in e401_id and "身份令牌" in e401_id and "invalid_token" in e401_id
                  and "ER2_PROXY_TOKEN" not in e401_id, e401_id or "没有报错")
            saved = os.environ.pop("ER2_PROXY_TOKEN", None)
            try:
                before = fetched
                e_none = await error_of(Er2LiveAuthError, Er2LiveClient(url=url, identity_token=identity).ask(PONG))
            finally:
                if saved is not None:
                    os.environ["ER2_PROXY_TOKEN"] = saved
            check("没有代理 token（没传、环境变量也没有）：不去取身份令牌，直接报错并说明要设 ER2_PROXY_TOKEN",
                  "ER2_PROXY_TOKEN" in e_none and fetched == before, e_none or "没有报错")
    finally:
        lg.removeHandler(collector)
        lg.setLevel(old_level)
        lg.propagate = old_propagate

    # 取身份令牌：换掉 subprocess.run，不真的跑 gcloud
    calls: list[list[str]] = []
    real_run, saved_account = subprocess.run, os.environ.get("ER2_PROXY_ACCOUNT")

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="token-from-gcloud\n", stderr="")

    def failing_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Some notice.\nERROR: (gcloud.auth.print-identity-token) "
                                                                     "Reauthentication failed.\n")
    try:
        subprocess.run = fake_run
        os.environ["ER2_PROXY_ACCOUNT"] = "someone@example.com"
        t1 = er2.fetch_identity_token()
        os.environ["ER2_PROXY_ACCOUNT"] = ""
        t2 = er2.fetch_identity_token()
        subprocess.run = failing_run
        try:
            er2.fetch_identity_token()
            e_gcloud = ""
        except Er2LiveAuthError as e:
            e_gcloud = str(e)
            seen.append(e_gcloud)
    finally:
        subprocess.run = real_run
        if saved_account is None:
            os.environ.pop("ER2_PROXY_ACCOUNT", None)
        else:
            os.environ["ER2_PROXY_ACCOUNT"] = saved_account
    check("取身份令牌：跑 gcloud auth print-identity-token，ER2_PROXY_ACCOUNT 非空时带 --account；gcloud 失败时报它的 ERROR 行",
          t1 == t2 == "token-from-gcloud" and calls == [["gcloud", "auth", "print-identity-token", "--account=someone@example.com"],
                                                        ["gcloud", "auth", "print-identity-token"]]
          and "Reauthentication failed" in e_gcloud, e_gcloud or "没有报错")

    secrets = (FAKE_IDENTITY, FAKE_PROXY_TOKEN, UNVERIFIABLE_IDENTITY, "wrong-identity", "wrong-proxy-token",
               "token-from-gcloud")
    leaked = [t for t in seen if any(s in t for s in secrets)]
    check(f"身份令牌和代理 token 都没有出现在日志和报错里（查了 {len(seen)} 条）", not leaked and len(seen) >= 8,
          f"泄露：{leaked}" if leaked else "")


# ====================================================================== 在线：真实的 er2-live-proxy
def red_square(x0: int, y0: int, size: int = 120):
    """白底 640x360 上画一个红色方块 →（PNG, JPEG, 方块范围 (y0, x0, y1, x1)，按 0–1000 归一化）。"""
    img = np.full((360, 640, 3), 255, np.uint8)
    img[y0:y0 + size, x0:x0 + size] = (0, 0, 255)               # BGR：红
    box = (y0 / 0.36, x0 / 0.64, (y0 + size) / 0.36, (x0 + size) / 0.64)
    return (cv2.imencode(".png", img)[1].tobytes(),
            cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes(), box)


def point_in(answer: str, box) -> tuple[bool, str]:
    """回答里的点（[y, x]，0–1000）在不在方块里。"""
    try:
        y, x = parse_json_answer(answer)[0]["point"]
    except (Er2LiveError, LookupError, TypeError, ValueError):
        return False, f"回答里解析不出点：{answer[:160]!r}"
    return (box[0] <= y <= box[2] and box[1] <= x <= box[3],
            f"点 [y={y}, x={x}]；方块 y {box[0]:.0f}–{box[2]:.0f}、x {box[1]:.0f}–{box[3]:.0f}")


async def online(image_path) -> None:
    if not os.getenv("ER2_PROXY_TOKEN", "").strip():
        check("真的连上 er2-live-proxy", False, "没有环境变量 ER2_PROXY_TOKEN（取值方法见 README 的“ER2 Live”一节），在线部分没有跑")
        return

    async def step(desc: str, fn) -> None:
        try:
            ok, detail = await fn()
        except Er2LiveError as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        check(desc, ok, detail)

    er = Er2LiveClient()
    print(f"  代理：{er.url}\n  取身份令牌的 gcloud 账号：{os.getenv('ER2_PROXY_ACCOUNT', '').strip() or 'gcloud 当前账号'}")

    async def pong():
        t0 = time.monotonic()
        a = await er.ask(PONG)
        return is_pong(a), f"{a!r}（含建连 {time.monotonic() - t0:.1f} s）"
    await step(f"文字：发 “{PONG}”，回 pong", pong)
    if not er.connected:                    # 没连上：后面的不用跑了
        await er.close()
        return

    async def memory():
        a = await er.ask("Which word did you reply with just now? Answer with that one word only.")
        return "pong" in a.lower(), repr(a)
    await step("同一连接里接着问：记得上文", memory)

    async def tally():
        await er.send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": PONG}]}], "turnComplete": True}})
        kinds: dict[str, int] = {}
        transcript = in_model_turn = ""
        async for msg in er.receive():
            for key, value in msg.items():
                for name in ([f"serverContent.{k}" for k in value] if key == "serverContent" else [key]):
                    kinds[name] = kinds.get(name, 0) + 1
            sc = msg.get("serverContent") or {}
            transcript += (sc.get("outputTranscription") or {}).get("text") or ""
            in_model_turn += "".join(p.get("text") or "" for p in (sc.get("modelTurn") or {}).get("parts") or [])
        return is_pong(transcript), (f"outputTranscription 里：{transcript!r}；modelTurn 里的文字：{in_model_turn!r}；"
                                     f"收到的消息：{kinds}")
    await step("一轮里实际收到的消息：回答在 outputTranscription 里", tally)

    png, _, box = red_square(400, 60)

    async def image_png():
        return point_in(await er.ask(POINT, image=png, mime_type="image/png"), box)
    await step("带图的一问（PNG）：指出红色方块，点落在方块里", image_png)
    _, jpg, box_j = red_square(90, 200)

    async def image_jpeg():
        return point_in(await er.ask(POINT, image=jpg, mime_type="image/jpeg"), box_j)
    await step("带图的一问（JPEG，方块换了位置）：点落在方块里", image_jpeg)
    await er.close()

    er = Er2LiveClient()                    # 新会话：没见过上面两张图
    png2, _, box2 = red_square(260, 30)

    async def realtime():
        await er.send_frame(png2, "image/png")
        return point_in(await er.ask(POINT, realtime=True), box2)
    await step(f"实时流（新会话）：推一帧（PNG）→ 隔 {er.frame_settle_s:g} s → 提问，点落在方块里", realtime)

    async def reconnect():
        n = er.sessions
        await er.close()
        a = await er.ask(PONG)
        return is_pong(a) and er.sessions == n + 1, f"{a!r}，第 {er.sessions} 个会话"
    await step("断开后再问：重新取身份令牌、重新建连", reconnect)

    if image_path:
        data = open(image_path, "rb").read()
        mime = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"

        async def real_image():
            a = await er.ask("Describe this image in one short sentence.", image=data, mime_type=mime)
            return bool(a), f"{os.path.basename(image_path)}（{mime}，{len(data) // 1024} KB）→ {a!r}"
        await step("真实图片：一句话描述", real_image)
    await er.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="检查 ER2 Live 客户端（er2_live_client.py）")
    ap.add_argument("--offline", action="store_true", help="只跑离线部分（本机假代理），不连真实服务")
    ap.add_argument("--image", help="在线部分再用这张真实图片（JPEG / PNG）问一句")
    args = ap.parse_args()
    load_dotenv()
    logging.basicConfig(level=logging.INFO, format="  %(asctime)s %(message)s", datefmt="%H:%M:%S")
    print("[1] 离线：对照本机的假代理")
    asyncio.run(offline())
    if not args.offline:
        print("\n[2] 在线：真的连 er2-live-proxy")
        asyncio.run(online(args.image))
    print()
    if failed:
        print(f"❌ {failed} 条没过")
        sys.exit(1)
    print("✅ 离线部分通过（真实服务没有测）" if args.offline else "✅ 全部通过")


if __name__ == "__main__":
    main()
