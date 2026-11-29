# -*- coding: utf-8 -*-
"""抖音私信「无浏览器」直发通道。

为什么要它：原发送路径要先用 Playwright 打开/复用 creator 聊天页，再在页面里
发 fetch。冷启动 + 分片失效重试 + 会话列表 DOM 等待叠起来，单条私信实测 80~120 秒；
而且一旦某次卡住，它会一直占着账号租约，后面的发送全部排队超时。

实测（抓包）证明发送只需要两件事：
  1. creator.douyin.com 的 cookie
  2. ``get_message_by_init`` 响应里带的会话 ticket + self_id

所以这里直接用 requests 走两步（初始化拿 ticket → 发送），完全不碰浏览器：
  * 有加密凭据（storage_state）就能跑，不需要进程内常驻页面；
  * 单条发送通常 0.5~2 秒；
  * 失败也不会把浏览器/租约卡死。

上层用法：``try: send_text_direct(...) except: 回退浏览器路径``。
"""
from __future__ import annotations

import time
from pathlib import Path

import requests
from loguru import logger

import douyin_im_api as api


class DirectSendUnavailable(RuntimeError):
    """直发通道不可用（凭据缺失/连接失败）——调用方应回退浏览器路径。"""


def _read_cookies(account: dict) -> str:
    """从加密凭据里取 douyin 域 cookie，拼成 Cookie 头。

    凭据文件可能正被同步任务重写（同步结束会落盘 storage_state），
    那种瞬间解密会失败——重试一次即可，不要因此回退到很慢的浏览器路径。
    """
    cookie_path = Path(str(account.get("cookie_path") or ""))
    if not cookie_path.exists():
        raise DirectSendUnavailable("凭据文件不存在")
    try:
        from utils.credential_crypto import read_storage_state
    except Exception as exc:  # pragma: no cover
        raise DirectSendUnavailable(f"无法读取凭据模块: {exc}") from exc

    last_error: Exception | None = None
    state = None
    for attempt in range(2):
        try:
            state = read_storage_state(cookie_path)
            break
        except Exception as exc:
            last_error = exc
            time.sleep(0.2)
    if state is None:
        raise DirectSendUnavailable(f"凭据解密失败: {last_error}")

    cookies = (state or {}).get("cookies") or []
    pairs = []
    for cookie in cookies:
        domain = str(cookie.get("domain") or "")
        if not (domain.endswith("douyin.com") or domain.endswith("snssdk.com")):
            continue
        name = cookie.get("name")
        value = cookie.get("value")
        if name and value is not None:
            pairs.append(f"{name}={value}")
    if not pairs:
        raise DirectSendUnavailable("凭据里没有 douyin cookie")
    return "; ".join(pairs)


def _env_for(account: dict) -> dict:
    """取该账号的浏览器指纹，保证 field15 的头与真实页面一致。"""
    try:
        from utils.account_fingerprint import fingerprint_for_storage

        fingerprint = fingerprint_for_storage(str(account.get("cookie_path") or ""))
    except Exception:
        fingerprint = None
    try:
        return api._fingerprint_env(fingerprint)
    except Exception:
        return {}


def _headers(cookie: str, user_agent: str) -> dict:
    return {
        "cookie": cookie,
        "content-type": "application/x-protobuf",
        "accept": "*/*",
        "origin": "https://creator.douyin.com",
        "referer": "https://creator.douyin.com/creator-micro/data/following/chat",
        "user-agent": user_agent or api.DEFAULT_USER_AGENT,
        "accept-encoding": "identity",
    }


def _post(url: str, body: bytes, cookie: str, user_agent: str, timeout: float) -> bytes:
    try:
        resp = requests.post(
            url, data=body, headers=_headers(cookie, user_agent), timeout=timeout,
        )
    except requests.RequestException as exc:
        # 连接层失败 → 上层回退浏览器路径
        raise DirectSendUnavailable(f"直连 imapi 失败: {exc}") from exc
    if resp.status_code >= 500:
        raise DirectSendUnavailable(f"imapi {resp.status_code}")
    if resp.status_code >= 400:
        raise api.DouyinImApiError(f"imapi 返回 HTTP {resp.status_code}")
    if not resp.content:
        raise api.DouyinImApiError("imapi 返回空响应（cookie 可能已失效）")
    return resp.content


def _fetch_bundle(cookie: str, user_agent: str, env: dict, timeout: float) -> tuple[str, list[dict]]:
    """初始化：一次拿到 self_id + 全量会话（含 ticket）。"""
    body = api._build_request(
        api.MESSAGE_INIT_COMMAND, api.MESSAGE_INIT_COMMAND, api._pb_int(2, 0),
        10001, 1, session_id="", profile=api.PROFILE_CREATOR, env=env,
    )
    raw = _post(api.MESSAGE_INIT_URL, body, cookie, user_agent, timeout)
    outer = api._pb_fields(raw)
    status_code = int(api._first(outer, 3, 0) or 0)
    if status_code:
        raise api.DouyinImApiError(
            api._text(api._first(outer, 4), 200) or f"初始化失败 status={status_code}"
        )
    self_id = api._text(api._first(outer, 13), 160)
    response_blob = api._first(outer, 6, b"")
    if not response_blob:
        raise api.DouyinImApiError("初始化响应缺少 body")
    response_fields = api._pb_fields(response_blob)
    payload = api._first(response_fields, api.MESSAGE_INIT_COMMAND, b"")
    if not payload and len(response_fields) == 1:
        payload = response_fields[0][2]
    split = api._split_init_payload(bytes(payload), self_id)
    return self_id or "0", list(split.get("conversations") or [])


def _pick_conversation(conversations: list[dict], conversation_id: str, short_id: str = "") -> dict | None:
    for conv in conversations:
        if conversation_id and str(conv.get("conversation_id") or "") == str(conversation_id):
            return conv
    if short_id:
        for conv in conversations:
            if str(conv.get("conversation_short_id") or "") == str(short_id):
                return conv
    return None


def send_text_direct(
    account: dict,
    contact: dict,
    text: str,
    client_message_id: str,
    *,
    timeout: float = 20.0,
) -> dict:
    """不用浏览器直接发一条文本私信。

    只抛两类异常：
      * ``DirectSendUnavailable`` —— 通道不可用，调用方应回退浏览器路径；
      * ``api.DouyinImApiError`` —— 服务端明确拒绝（**不要重试**，避免重复发送）。
    """
    text = api._text(text, 4000)
    client_message_id = api._text(client_message_id, 160)
    conversation_id = api._text(contact.get("external_conversation_id"), 200)
    if not text:
        raise api.DouyinImApiError("回复内容不能为空")
    if not conversation_id:
        raise DirectSendUnavailable("缺少会话 ID")

    cookie = _read_cookies(account)
    env = _env_for(account)
    user_agent = str(env.get("ua") or api.DEFAULT_USER_AGENT)

    started = time.monotonic()
    self_id, conversations = _fetch_bundle(cookie, user_agent, env, timeout)
    target = _pick_conversation(
        conversations, conversation_id,
        api._text(contact.get("conversation_short_id"), 80),
    )
    if not target:
        raise api.DouyinImApiError("会话列表里找不到目标会话（请先同步一次私信）")

    ticket = api._text(target.get("ticket"), 4000)
    short_id = str(target.get("conversation_short_id") or contact.get("conversation_short_id") or "0")
    conv_type = int(target.get("conversation_type") or contact.get("conversation_type") or 1)
    if not ticket:
        raise api.DouyinImApiError("会话没有 ticket，无法发送")

    send_time = str(round(time.time() * 1000, 1))
    payload = b"".join((
        api._pb_bytes(1, conversation_id),
        api._pb_int(2, conv_type),
        api._pb_int(3, int(short_id or 0)),
        api._pb_bytes(4, __import__("json").dumps(
            {"aweType": 700, "type": 0, "richTextInfos": [], "text": text},
            ensure_ascii=False, separators=(",", ":"),
        )),
        api._pb_map(5, {
            "s:mentioned_users": "",
            "s:client_message_id": client_message_id,
            "s:stime": send_time,
        }),
        api._pb_int(6, 7),
        api._pb_bytes(7, ticket),
        api._pb_bytes(8, client_message_id),
    ))
    body = api._build_request(
        api.MESSAGE_SEND_COMMAND, api.MESSAGE_SEND_COMMAND, payload,
        10002, 0, session_id=self_id, profile=api.PROFILE_PCIM, env=env,
    )
    raw = _post(api.MESSAGE_SEND_URL, body, cookie, user_agent, timeout)
    outer = api._pb_fields(raw)
    status_code = int(api._first(outer, 3, 0) or 0)
    if status_code:
        raise api.DouyinImApiError(
            api._text(api._first(outer, 4), 200) or f"发送失败 status={status_code}"
        )
    response_blob = api._first(outer, 6, b"")
    if not response_blob:
        raise api.DouyinImApiError("发送响应缺少 body（未确认送达）")
    ack_blob = api._first(api._pb_fields(response_blob), api.MESSAGE_SEND_COMMAND, b"")
    ack = api.decode_send_ack(bytes(ack_blob))
    if not ack.get("verified"):
        raise api.DouyinImApiError(
            f"抖音拒绝发送：{ack.get('reason') or ack.get('status')}"
        )
    logger.info(
        "抖音直发成功(无浏览器) 会话={} 耗时={}ms", conversation_id,
        int((time.monotonic() - started) * 1000),
    )
    return {
        "delivery_status": "sent",
        "platform_message_id": str(ack.get("platform_message_id") or ""),
        "client_message_id": str(ack.get("client_message_id") or client_message_id),
        "sent_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ack_source": "direct_im_api",
        "ack_status": int(ack.get("status") or 0),
        "transport": "douyin-im-direct",
    }
