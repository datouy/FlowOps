# -*- coding: utf-8 -*-
"""抓取抖音私信真实数据通道（HTTP + WebSocket），用于替代失效的 imapi HTTP 信封。

为什么不用注入
--------------
patchright（项目用的 stealth 版 Playwright）实测 **不执行**
``context.add_init_script`` / ``page.add_init_script`` 注入的脚本
（``window.__probe_ok`` 读不到），所以页面内 hook 方案抓不到任何请求。
这里改用 Playwright 原生事件 ``page.on("response")`` 与
``page.on("websocket")`` + ``framereceived/framesent``，不依赖注入。

已知事实（2026-11 实测）
------------------------
抖音创作者中心私信页已经不是 ``imapi.douyin.com`` 的 HTTP protobuf：

* 实时通道：``wss://frontier-im.douyin.com/ws/v2?aid=2906&device_id=...
  &access_key=...&device_platform=douyin_pc&version_code=360000``
* 取 token：``/web/api/v1/im/token/``、``/aweme/v1/creator/im/user_token/``
* 未读/通知：``/aweme/v1/creator/user_message/unread_count/``、
  ``/aweme/v1/creator/user_message/notice/``、``/aweme/v1/creator/msg/top/``
* 前端是微前端：``lf3-social.iesdouyin.com/obj/douyin-social-cdn/pcim/``

用法
----
    python tools/capture_douyin_im_envelope.py --probe          # 只校验凭据
    python tools/capture_douyin_im_envelope.py                  # 抓 25 秒
    python tools/capture_douyin_im_envelope.py --headed --clicks 3
    python tools/capture_douyin_im_envelope.py --seconds 40 --json-limit 400000

产物
----
    tools/out/douyin_im_capture-latest.json
        结构：http[] / websockets[] / ws_frames[] / hosts{}
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

CHAT_URL = "https://creator.douyin.com/creator-micro/data/following/chat"
OUT_DIR = Path(__file__).resolve().parent / "out"

API_HOST_HINTS = ("douyin.com", "iesdouyin.com", "amemv.com", "bytedance.com")
IM_URL_HINTS = (
    "/im/", "im/token", "user_message", "msg/top", "conversation",
    "message", "stranger", "unread", "frontier-im", "pcim", "imapi.douyin.com",
)

ENVELOPE_HEADER_KEYS = (
    "content-type", "user-agent", "x-secsdk-csrf-token", "x-tt-token",
    "x-tt-trace-id", "x-tt-session-did", "x-ms-token", "x-bogus",
    "x-tt-passport-csrf-token", "x-tt-logid", "referer", "origin",
    "accept", "x-requested-with",
)


def interesting(url: str) -> bool:
    host = urlsplit(url).netloc.lower()
    if not any(hint in host for hint in API_HOST_HINTS):
        return False
    return True


def looks_im(url: str) -> bool:
    lowered = url.lower()
    return any(hint in lowered for hint in IM_URL_HINTS)


def load_account(name: str) -> dict:
    account_db = PROJECT_ROOT / "db" / "database.db"
    with sqlite3.connect(str(account_db), timeout=15) as conn:
        conn.row_factory = sqlite3.Row
        if name:
            row = conn.execute(
                "SELECT * FROM user_info WHERE type=3 AND status=1 AND userName=?",
                (name,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM user_info WHERE type=3 AND status=1 ORDER BY id LIMIT 1"
            ).fetchone()
    if not row:
        raise SystemExit("没有可用的抖音登录账号（type=3, status=1）。")
    return dict(row)


def resolve_credential(file_name: str) -> Path:
    from utils.credential_crypto import resolve_credential_path

    raw = PROJECT_ROOT / "cookiesFile" / Path(str(file_name)).name
    resolved = resolve_credential_path(raw)
    if resolved is None:
        raise SystemExit(f"凭据文件不可用: {raw}")
    return resolved


def b64(payload) -> str:
    if isinstance(payload, str):
        return base64.b64encode(payload.encode("utf-8", "surrogateescape")).decode("ascii")
    if isinstance(payload, (bytes, bytearray)):
        return base64.b64encode(bytes(payload)).decode("ascii")
    return ""


def try_protobuf(payload: bytes) -> dict | None:
    """尽力用项目的 protobuf 解析器看一眼前几个字段。"""
    try:
        import douyin_im_api as api

        fields = api._pb_fields(payload)
    except Exception:
        return None
    out = []
    for number, wire, value in fields[:24]:
        if wire == 0:
            rendered = f"int:{value}"
        elif wire == 2:
            raw = bytes(value)
            try:
                text = raw.decode("utf-8")
                ok = sum(1 for ch in text if ch.isprintable() or ch in "\r\n\t")
                rendered = (
                    f"str:{text[:120]!r}"
                    if ok >= max(1, len(text) * 0.9)
                    else f"bytes[{len(raw)}]:{raw[:24].hex()}"
                )
            except UnicodeDecodeError:
                rendered = f"bytes[{len(raw)}]:{raw[:24].hex()}"
        else:
            rendered = f"wire{wire}[{len(value)}]"
        out.append({"field": number, "wire": wire, "value": rendered[:160]})
    return {"field_count": len(fields), "head": out}


async def run(args) -> dict:
    from utils import credential_crypto
    from utils.account_fingerprint import (
        context_options,
        fingerprint_for_storage,
        fingerprint_init_script,
    )

    account = load_account(args.account)
    cookie_path = resolve_credential(account.get("filePath") or "")
    state = credential_crypto.read_storage_state(cookie_path)
    if not isinstance(state, dict) or not state.get("cookies"):
        raise SystemExit("凭据解密后没有 cookies，登录态不可用。")

    if args.probe:
        domains = sorted({str(c.get("domain")) for c in state.get("cookies", [])})
        print(f"账号      : {account.get('userName')} (id={account.get('id')})")
        print(f"凭据文件  : {cookie_path}")
        print(f"cookie 数 : {len(state.get('cookies', []))}")
        print(f"域名      : {', '.join(domains)}")
        print("凭据可读，未启动浏览器。")
        return {}

    fingerprint = fingerprint_for_storage(cookie_path)
    options = context_options(fingerprint) if fingerprint else {}
    init_script = fingerprint_init_script(fingerprint) if fingerprint else ""
    proxy = None
    try:
        from utils.account_environment import proxy_settings

        proxy = proxy_settings(cookie_path)
    except Exception:
        proxy = None

    try:
        from patchright.async_api import async_playwright

        engine = "patchright"
    except Exception:
        from playwright.async_api import async_playwright

        engine = "playwright"

    http_responses: list = []
    ws_meta: list[dict] = []
    ws_frames: list[dict] = []
    ws_counter = {"n": 0}

    def on_response(response):
        try:
            if interesting(response.url):
                http_responses.append(response)
        except Exception:
            pass

    def on_websocket(ws):
        ws_counter["n"] += 1
        index = ws_counter["n"]
        ws_meta.append({"index": index, "url": ws.url})
        state_holder = {"frames": 0, "bytes": 0}

        def record(direction):
            def handler(payload):
                if len(ws_frames) >= args.max_frames:
                    return
                state_holder["frames"] += 1
                if isinstance(payload, (bytes, bytearray)):
                    raw = bytes(payload)
                    state_holder["bytes"] += len(raw)
                    ws_frames.append({
                        "ws": index, "direction": direction, "kind": "binary",
                        "length": len(raw), "b64": b64(raw),
                        "protobuf": try_protobuf(raw) if len(raw) <= 65536 else None,
                        "head_hex": raw[:64].hex(),
                    })
                else:
                    text = str(payload)
                    state_holder["bytes"] += len(text)
                    ws_frames.append({
                        "ws": index, "direction": direction, "kind": "text",
                        "length": len(text), "text": text[:20000],
                    })
            return handler

        try:
            ws.on("framereceived", record("received"))
            ws.on("framesent", record("sent"))
        except Exception as exc:
            print(f"WS 帧监听注册失败: {exc}")

    print(f"浏览器引擎: {engine}")
    print(f"账号      : {account.get('userName')} (id={account.get('id')})")
    print(f"代理      : {proxy or '直连'}")
    print(f"模式      : {'有窗口' if args.headed else '无头'}")

    playwright = await async_playwright().start()
    browser = None
    context = None
    try:
        browser = await playwright.chromium.launch(
            headless=not args.headed,
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled", "--lang=zh-CN"],
        )
        launch_opts = dict(options)
        for key in ("args", "headless", "executable_path", "channel"):
            launch_opts.pop(key, None)
        if proxy:
            launch_opts["proxy"] = proxy
        context = await browser.new_context(storage_state=state, **launch_opts)
        if init_script:
            await context.add_init_script(script=init_script)

        page = await context.new_page()
        page.on("response", on_response)
        page.on("websocket", on_websocket)

        print(f"打开: {CHAT_URL}")
        await page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(6000)

        try:
            items = await page.query_selector_all(
                '[data-e2e="conversation-item"], .semi-list-item'
            )
            print(f"会话行: {len(items)}")
            for element in items[: args.clicks]:
                try:
                    await element.click(timeout=3000)
                    await page.wait_for_timeout(2000)
                except Exception:
                    continue
        except Exception as exc:
            print(f"点击会话失败（继续等待）: {exc}")

        print(f"观察剩余 {args.seconds} 秒……")
        await page.wait_for_timeout(int(args.seconds * 1000))

        # 落地 HTTP 响应体
        http_items: list[dict] = []
        hosts: dict[str, int] = {}
        for response in http_responses:
            url = response.url
            try:
                hosts[urlsplit(url).netloc] = hosts.get(urlsplit(url).netloc, 0) + 1
            except Exception:
                pass
            if not looks_im(url):
                continue
            item = {"url": url[:400], "status": response.status,
                    "content_type": (response.headers or {}).get("content-type", "")}
            # 请求体才是外层信封，必须抓：Playwright 的 post_data_buffer 给原始字节。
            try:
                request = response.request
                item["method"] = request.method
                item["request_headers"] = dict(request.headers or {})
                buffer = request.post_data_buffer
                if buffer:
                    item["request_body_len"] = len(buffer)
                    item["request_body_b64"] = base64.b64encode(bytes(buffer)).decode("ascii")
                    item["request_protobuf"] = (
                        try_protobuf(bytes(buffer)) if len(buffer) <= 65536 else None
                    )
            except Exception as exc:
                item["request_error"] = str(exc)[:160]
            try:
                body = await response.text()
                if len(body) > args.json_limit:
                    body = body[: args.json_limit] + "...<truncated>"
                item["body"] = body
                try:
                    item["json"] = json.loads(body)
                except Exception:
                    pass
            except Exception as exc:
                item["body_error"] = str(exc)[:160]
            http_items.append(item)

        return {
            "captured_at": datetime.now().strftime("%Y%m%d-%H%M%S"),
            "chat_url": CHAT_URL,
            "engine": engine,
            "hosts": hosts,
            "http": http_items,
            "websockets": ws_meta,
            "ws_frames": ws_frames,
        }
    finally:
        try:
            if context is not None:
                await context.close()
        except Exception:
            pass
        try:
            if browser is not None:
                await browser.close()
        except Exception:
            pass
        try:
            await playwright.stop()
        except Exception:
            pass


def _brief(values) -> str:
    if values is None:
        return "-"
    parts = []
    for value in values:
        if isinstance(value, int):
            parts.append(str(value))
        elif isinstance(value, (bytes, bytearray)):
            raw = bytes(value)
            try:
                parts.append(repr(raw.decode("utf-8")[:40]))
            except UnicodeDecodeError:
                parts.append(f"0x{raw[:12].hex()}")
        else:
            parts.append(str(value)[:40])
    return "|".join(parts)[:90]


def analyze_imapi(http_items: list[dict]) -> None:
    """把 imapi.douyin.com 的真实信封与 _build_request 逐字段对比。"""
    targets = [
        item for item in http_items
        if "imapi.douyin.com" in (item.get("url") or "")
    ]
    print()
    print("=" * 74)
    print(f"imapi.douyin.com 请求信封（{len(targets)} 条）")
    print("=" * 74)
    if not targets:
        print("没有抓到 imapi 请求：该类数据可能已全部改走 WebSocket。")
        return
    try:
        import douyin_im_api as api
    except Exception as exc:
        print("无法导入 douyin_im_api:", exc)
        return

    for item in targets:
        path = urlsplit(item.get("url") or "").path
        print()
        print(f"[{item.get('method')}] {path}  status={item.get('status')} "
              f"request_body={item.get('request_body_len', 0)}B")
        headers = item.get("request_headers") or {}
        for key in ENVELOPE_HEADER_KEYS:
            value = headers.get(key)
            if value:
                print(f"    hdr {key}: {str(value)[:90]}")

        proto = item.get("request_protobuf") or {}
        for field in proto.get("head") or []:
            print(f"      #{field['field']:<3} wire={field['wire']}  {field['value']}")

        body_b64 = item.get("request_body_b64")
        if not body_b64:
            continue
        try:
            outer = api._pb_fields(base64.b64decode(body_b64))
        except Exception as exc:
            print(f"    外层解析失败: {exc}")
            continue

        command = next((v for n, w, v in outer if n == 1 and w == 0), None)
        sequence = next((v for n, w, v in outer if n == 2 and w == 0), None)
        inner = next((v for n, w, v in outer if n == 8 and w == 2), b"")
        if inner:
            nested = try_protobuf(bytes(inner))
            if nested:
                print("    内层 payload：")
                for field in nested["head"][:10]:
                    print(f"      #{field['field']:<3} wire={field['wire']}  {field['value']}")
        if not command:
            continue
        try:
            ours = api._build_request(
                int(command), int(command), b"\x08\x01", int(sequence or 10001)
            )
            ours_map: dict = {}
            for number, _w, value in api._pb_fields(ours):
                ours_map.setdefault(number, []).append(value)
            real_map: dict = {}
            for number, _w, value in outer:
                real_map.setdefault(number, []).append(value)
            print(f"    与 _build_request 对比（command={command}）：")
            for number in sorted(set(ours_map) | set(real_map)):
                mine = ours_map.get(number)
                real = real_map.get(number)
                flag = "" if mine == real else "   <-- 不一致"
                print(f"      #{number:<3} 我方={_brief(mine)}  真实={_brief(real)}{flag}")
        except Exception as exc:
            print("    对比失败:", exc)


def summarize(result: dict) -> None:
    if not result:
        return
    print()
    print("=" * 74)
    print("抓包结果")
    print("=" * 74)
    hosts = result.get("hosts") or {}
    print("API 域名分布：")
    for host, count in sorted(hosts.items(), key=lambda x: -x[1])[:15]:
        print(f"  {count:>4}  {host}")

    print()
    websockets = result.get("websockets") or []
    frames = result.get("ws_frames") or []
    print(f"WebSocket 连接: {len(websockets)}，帧: {len(frames)}")
    for ws in websockets:
        related = [f for f in frames if f.get("ws") == ws["index"]]
        recv = sum(1 for f in related if f["direction"] == "received")
        sent = sum(1 for f in related if f["direction"] == "sent")
        binary = sum(1 for f in related if f.get("kind") == "binary")
        print(f"  #{ws['index']} {ws['url'][:150]}")
        print(f"       收到 {recv} 帧 / 发出 {sent} 帧 / 二进制 {binary} 帧")

    print()
    http_items = result.get("http") or []
    print(f"IM 相关 HTTP 响应: {len(http_items)}")
    for item in http_items[:20]:
        print(f"  {item['status']}  {item['content_type'][:40]:<40} {item['url'][:110]}")

    # 二进制帧的 protobuf 头，这是替换 imapi 的关键线索
    binary_frames = [f for f in frames if f.get("kind") == "binary" and f.get("protobuf")]
    if binary_frames:
        print()
        print(f"二进制帧（protobuf 解析成功）: {len(binary_frames)}")
        shown = 0
        for frame in binary_frames:
            if shown >= 6:
                break
            proto = frame["protobuf"]
            print(f"  {frame['direction']} len={frame['length']} "
                  f"fields={proto['field_count']} head={frame['head_hex'][:40]}")
            for field in proto["head"][:8]:
                print(f"      #{field['field']:<3} wire={field['wire']}  {field['value']}")
            shown += 1

    text_frames = [f for f in frames if f.get("kind") == "text"]
    if text_frames:
        print()
        print(f"文本帧: {len(text_frames)}，样例：")
        for frame in text_frames[:3]:
            print(f"  {frame['direction']} {frame['text'][:300]}")

    analyze_imapi(http_items)


def main() -> int:
    parser = argparse.ArgumentParser(description="抓取抖音私信 HTTP + WebSocket 通道")
    parser.add_argument("--account", default="", help="抖音账号名，默认第一个可用账号")
    parser.add_argument("--headed", action="store_true", help="显示浏览器窗口")
    parser.add_argument("--probe", action="store_true", help="只校验凭据，不启动浏览器")
    parser.add_argument("--seconds", type=float, default=25.0, help="点击后继续观察的秒数")
    parser.add_argument("--clicks", type=int, default=3, help="自动点开的会话数")
    parser.add_argument("--json-limit", type=int, default=200000, help="单个 JSON 响应体上限")
    parser.add_argument("--max-frames", type=int, default=800, help="WS 帧上限")
    args = parser.parse_args()

    result = asyncio.run(run(args))
    if args.probe or not result:
        return 0

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    latest = OUT_DIR / "douyin_im_capture-latest.json"
    stamped = OUT_DIR / f"douyin_im_capture-{result['captured_at']}.json"
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    latest.write_text(payload, encoding="utf-8")
    stamped.write_text(payload, encoding="utf-8")
    print(f"已写入: {stamped}")
    summarize(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
