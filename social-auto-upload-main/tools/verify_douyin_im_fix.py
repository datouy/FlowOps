# -*- coding: utf-8 -*-
"""验证 douyin_im_api 修复：真实发请求 + 与抓包信封逐字段比对。

用法：
    python tools/verify_douyin_im_fix.py
    python tools/verify_douyin_im_fix.py --account "抖音账号1" --limit 10
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import douyin_im_api as api  # noqa: E402 - project root must be importable first

CHAT_URL = "https://creator.douyin.com/creator-micro/data/following/chat"
CAPTURE = Path(__file__).resolve().parent / "out" / "douyin_im_capture-latest.json"


def load_account(name: str) -> dict:
    with sqlite3.connect(str(PROJECT_ROOT / "db" / "database.db"), timeout=15) as conn:
        conn.row_factory = sqlite3.Row
        sql = "SELECT * FROM user_info WHERE type=3 AND status=1"
        args: tuple = ()
        if name:
            sql += " AND userName=?"
            args = (name,)
        row = conn.execute(sql + " ORDER BY id LIMIT 1", args).fetchone()
    if not row:
        raise SystemExit("没有可用抖音账号。")
    return dict(row)


def resolve_credential(file_name: str) -> Path:
    from utils.credential_crypto import resolve_credential_path

    raw = PROJECT_ROOT / "cookiesFile" / Path(str(file_name)).name
    resolved = resolve_credential_path(raw)
    if resolved is None:
        raise SystemExit(f"凭据不可用: {raw}")
    return resolved


def _kv_pairs(fields) -> list[tuple[str, str]]:
    pairs = []
    for number, wire, value in fields:
        if number != 15 or wire != 2:
            continue
        try:
            sub = api._pb_fields(bytes(value))
        except Exception:
            continue
        name = api._text(api._first(sub, 1, b""), 200)
        val = api._text(api._first(sub, 2, b""), 400)
        pairs.append((name, val))
    return pairs


def compare_envelope(cmd: int, session_id: str, user_agent: str, env: dict) -> None:
    """字节级对齐：用与真实请求相同的序号和 payload 重建，整包比对。"""
    if not CAPTURE.is_file():
        print("（没有抓包文件，跳过信封比对）")
        return
    data = json.loads(CAPTURE.read_text(encoding="utf-8"))
    real_raw = None
    real_outer = None
    for item in data.get("http") or []:
        url = item.get("url") or ""
        if "imapi.douyin.com" not in url:
            continue
        b64 = item.get("request_body_b64")
        if not b64:
            continue
        try:
            outer = api._pb_fields(base64.b64decode(b64))
        except Exception:
            continue
        if next((v for n, w, v in outer if n == 1 and w == 0), None) == cmd:
            real_raw = base64.b64decode(b64)
            real_outer = outer
            break
    if real_raw is None or real_outer is None:
        print(f"（抓包里没有 cmd={cmd}，跳过）")
        return

    sequence = int(api._first(real_outer, 2, 0) or 0)
    request_status = int(api._first(real_outer, 6, 0) or 0)
    branch = api._text(api._first(real_outer, 7, b""), 200)
    profile = api.PROFILE_PCIM if "pc-im-group" in branch else api.PROFILE_CREATOR
    inner = api._first(real_outer, 8, b"")
    inner_fields = api._pb_fields(bytes(inner or b""))
    if not inner_fields:
        print("（抓包请求缺少内层 payload，跳过）")
        return
    request_field = inner_fields[0][0]
    payload = bytes(inner_fields[0][2])

    ours = api._build_request(
        cmd, request_field, payload, sequence, request_status,
        session_id=session_id, user_agent=user_agent, profile=profile, env=env,
    )

    print(f"\n== 字节级信封比对 cmd={cmd}（profile={'PCIM' if profile is api.PROFILE_PCIM else 'CREATOR'}）==")
    print(f"  真实 {len(real_raw)}B / 我方 {len(ours)}B")
    if ours == real_raw:
        print("  整包字节完全一致 ✅")
        return
    limit = min(len(ours), len(real_raw))
    offset = next((i for i in range(limit) if ours[i] != real_raw[i]), limit)
    print(f"  首个差异偏移: {offset}")
    lo = max(0, offset - 8)
    print(f"    真实: {real_raw[lo:offset + 16].hex()}")
    print(f"    我方: {ours[lo:offset + 16].hex()}")

    real_kv = _kv_pairs(real_outer)
    ours_kv = _kv_pairs(api._pb_fields(ours))
    print("  field15 逐项：")
    for index in range(max(len(real_kv), len(ours_kv))):
        real_item = real_kv[index] if index < len(real_kv) else ("-", "-")
        mine = ours_kv[index] if index < len(ours_kv) else ("-", "-")
        flag = "" if real_item == mine else "   <-- 不一致"
        print(f"    [{index}] {real_item[0]}  真实={real_item[1][:52]!r}  "
              f"我方={mine[1][:52]!r}{flag}")


def _brief(values) -> str:
    if values is None:
        return "-"
    out = []
    for value in values:
        if isinstance(value, int):
            out.append(str(value))
        elif isinstance(value, (bytes, bytearray)):
            raw = bytes(value)
            try:
                out.append(repr(raw.decode("utf-8")[:36]))
            except UnicodeDecodeError:
                out.append(f"0x{raw[:10].hex()}")
        else:
            out.append(str(value)[:36])
    return "|".join(out)[:80]


async def run(args) -> int:
    from utils import credential_crypto
    from utils.account_fingerprint import (
        context_options,
        fingerprint_for_storage,
        fingerprint_init_script,
    )

    account = load_account(args.account)
    cookie_path = resolve_credential(account.get("filePath") or "")
    state = credential_crypto.read_storage_state(cookie_path)
    fingerprint = fingerprint_for_storage(cookie_path)
    options = context_options(fingerprint) if fingerprint else {}
    init_script = fingerprint_init_script(fingerprint) if fingerprint else ""

    from patchright.async_api import async_playwright

    pw = await async_playwright().start()
    browser = await pw.chromium.launch(headless=True, args=["--no-sandbox", "--lang=zh-CN"])
    opts = dict(options)
    for key in ("args", "headless", "executable_path", "channel"):
        opts.pop(key, None)
    ctx = await browser.new_context(storage_state=state, **opts)
    if init_script:
        await ctx.add_init_script(script=init_script)
    page = await ctx.new_page()
    failures = 0
    try:
        print(f"账号: {account.get('userName')} (id={account.get('id')})")
        await page.goto(CHAT_URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(6000)

        client = api.DouyinImClient(page, fingerprint=fingerprint)
        session_id = await client.ensure_identity()
        print(f"session_id(device) = {session_id!r}")
        print(f"user_agent         = {client.user_agent[:60]!r}")
        if not session_id:
            print("⚠ 没取到 device_id，接口很可能返回空。")
            failures += 1

        compare_envelope(301, session_id, client.user_agent, client.env)
        compare_envelope(2043, session_id, client.user_agent, client.env)
        compare_envelope(610, session_id, client.user_agent, client.env)

        print("\n== 会话列表 ==")
        try:
            conversations = await client.list_conversations(limit=args.limit)
        except Exception as exc:
            print("  失败:", exc)
            conversations = []
            failures += 1
        print(f"  会话数: {len(conversations)}")
        for conv in conversations[:6]:
            print(f"    {conv.get('conversation_id')}  "
                  f"peer={conv.get('peer_user_id')}  "
                  f"name={conv.get('nickname')!r}  unread={conv.get('unread')}")
        if not conversations:
            failures += 1

        if conversations:
            target = conversations[0]
            print(f"\n== 拉取历史: {target.get('conversation_id')} ==")
            try:
                messages = await client.fetch_messages(target, max_pages=2, page_size=20)
            except Exception as exc:
                print("  失败:", exc)
                messages = []
                failures += 1
            print(f"  消息数: {len(messages)}")
            for msg in messages[-6:]:
                print(f"    {msg.get('sent_at')}  {msg.get('direction'):<8} "
                      f"type={msg.get('message_type'):<4} "
                      f"text={str(msg.get('text'))[:46]!r}")
            if not messages:
                failures += 1
    finally:
        try:
            await ctx.close()
        except Exception:
            pass
        try:
            await browser.close()
        except Exception:
            pass
        try:
            await pw.stop()
        except Exception:
            pass

    print("\n" + "=" * 60)
    print("结果：", "通过 ✅" if failures == 0 else f"{failures} 项失败 ❌")
    return 0 if failures == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="验证抖音 IM 接口修复")
    parser.add_argument("--account", default="")
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
