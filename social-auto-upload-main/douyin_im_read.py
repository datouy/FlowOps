# -*- coding: utf-8 -*-
"""抖音私信「无浏览器」读通道（快轮询用）。

原路径 `_scan_douyin` 无论 api_only 与否都要先起一个 Chat 页面（实测 page_ready
28 秒），再从页面里发 fetch。这里直接用 requests 打 `get_message_by_init`：
  * 一次请求拿到会话 + 最近消息 + ticket + self_id；
  * 不占浏览器事件循环、不占页面，读和写彻底分家；
  * 实测单轮从 108~423 秒降到 1~2 秒。
"""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from loguru import logger

import douyin_im_api as api

from douyin_im_direct import (
    DirectSendUnavailable,
    _env_for,
    _fetch_bundle,
    _read_cookies,
)


_SELF_ID: dict[int, str] = {}


def remember_self_id(account: dict, self_id: str) -> None:
    """把 self_id 记住：WS 的 device_id、301 的 session_id 都要它。"""
    key = int((account or {}).get("id") or 0)
    value = str(self_id or "").strip()
    if not key or not value:
        return
    _SELF_ID[key] = value
    try:
        import dm_ops

        with dm_ops.get_conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO dm_meta (key,value) VALUES (?,?)",
                (f"douyin_self_id:{key}", value),
            )
    except Exception:
        pass


def self_id_for(account: dict) -> str:
    """self_id：先内存、再库、最后空。空的时候推送通道会等下一轮 HTTP。"""
    key = int((account or {}).get("id") or 0)
    if not key:
        return ""
    cached = _SELF_ID.get(key)
    if cached:
        return cached
    try:
        import dm_ops

        with dm_ops.get_conn() as conn:
            row = conn.execute(
                "SELECT value FROM dm_meta WHERE key=?", (f"douyin_self_id:{key}",),
            ).fetchone()
        if row and row["value"]:
            _SELF_ID[key] = str(row["value"])
            return str(row["value"])
    except Exception:
        pass
    return ""


def _nickname_map(account_name: str) -> dict[str, str]:
    import dm_ops

    result: dict[str, str] = {}
    try:
        with dm_ops.get_conn() as c:
            rows = c.execute(
                "SELECT external_user_id, nickname FROM dm_contacts "
                "WHERE platform='抖音' AND account=? AND COALESCE(nickname,'')<>''",
                (account_name,),
            ).fetchall()
        for row in rows:
            key = str(row["external_user_id"] or "")
            if key:
                result[key] = str(row["nickname"] or "")
    except Exception:
        return {}
    return result


def build_scan_direct(account: dict, *, limit: int = 20, timeout: float = 20.0) -> dict:
    """产出一份与 `_scan_douyin` 同构的 scan 结果（rows/scanned/timings）。"""
    import douyin_dm_sync as ds

    started = time.monotonic()
    cookie = _read_cookies(account)
    env = _env_for(account)
    user_agent = str(env.get("ua") or api.DEFAULT_USER_AGENT)
    account_name = ds._account_name(account)

    self_id, conversations = _fetch_bundle(cookie, user_agent, env, timeout)
    remember_self_id(account, self_id)
    names = _nickname_map(account_name)
    rows: list[dict] = []
    timings = {
        "transport": "im_api_direct",
        "fetch_ms": int((time.monotonic() - started) * 1000),
        "api_errors": 0,
        "history_attempted": 0,
        "history_loaded": 0,
    }

    for conversation in conversations:
        if len(rows) >= limit:
            break
        ordered = list(conversation.get("recent_messages") or [])
        if not ordered:
            continue
        ordered.sort(key=api.message_order_key)
        history = ds._api_history_entries(ordered)
        if not history:
            continue

        raw_cid = str(conversation.get("conversation_id") or "")
        conv_type = int(conversation.get("conversation_type") or 0)
        is_group = conv_type != 1
        peer_id = ds._clean_text(conversation.get("peer_user_id"), 160)
        if not peer_id and not is_group:
            # 单聊 conversation_id 形如 0:1:{peer}:{self}
            parts = raw_cid.split(":")
            if len(parts) >= 3:
                peer_id = parts[2]
        if is_group:
            cid = "dy-group-" + hashlib.sha1(raw_cid.encode("utf-8")).hexdigest()[:20]
        else:
            cid = peer_id or (
                "dy-conversation-" + hashlib.sha1(raw_cid.encode("utf-8")).hexdigest()[:20]
            )

        user_id = ds._stable_user_id(cid)
        nickname = names.get(user_id) or names.get(peer_id) or ""
        latest = ordered[-1] if ordered else {}
        latest_text = ds._clean_text(latest.get("text"), 300)
        if not latest_text and latest.get("media_type"):
            latest_text = ds._unavailable_media_text(latest["media_type"])

        rows.append({
            "cid": cid,
            "dom_cid": "",
            "name": nickname,
            # 拿不到真实昵称就别让上层用空名去覆盖库里的备注
            "name_visible": bool(nickname),
            "avatar": ds._safe_media_url(conversation.get("icon")),
            "display_time": ds._clean_text(latest.get("sent_at"), 40),
            "preview": latest_text,
            "sent_at": ds._clean_text(latest.get("sent_at"), 40),
            "time_source": "douyin_im",
            "message_type": int(latest.get("message_type") or 0),
            "is_from_me": latest.get("direction") == "outbound",
            "is_recalled": False,
            "is_group": is_group,
            "is_stranger": bool(conversation.get("is_stranger")),
            "unread": int(conversation.get("unread") or 0),
            "history": history,
            "history_source": "im_api",
            "api_conversation_id": raw_cid,
            "conversation_type": conv_type,
            "conversation_short_id": str(conversation.get("conversation_short_id") or ""),
            "peer_user_id": peer_id,
        })
        timings["history_attempted"] += 1
        timings["history_loaded"] += 1

        try:
            import dm_ops

            dm_ops.update_contact_conversation_identity(
                "抖音", account_name, user_id,
                raw_conversation_id=raw_cid,
                conversation_type=conv_type,
                conversation_short_id=str(conversation.get("conversation_short_id") or ""),
                peer_user_id=peer_id,
            )
        except Exception:
            pass

    timings["total_ms"] = int((time.monotonic() - started) * 1000)
    return {"rows": rows, "scanned": len(rows), "timings": timings}


# ---------------------------------------------------------------- 增量通道

def _unwrap(raw: bytes, command: int) -> bytes:
    """剥掉 imapi 外层信封，拿到 ``command`` 对应的 body。"""
    outer = api._pb_fields(raw)
    status = int(api._first(outer, 3, 0) or 0)
    if status:
        raise api.DouyinImApiError(
            api._text(api._first(outer, 4), 200) or f"imapi 返回 status={status}"
        )
    blob = api._first(outer, 6, b"")
    if not blob:
        return b""
    fields = api._pb_fields(blob)
    body = api._first(fields, command, b"")
    if not body and len(fields) == 1:
        body = fields[0][2]
    return bytes(body or b"")


def fetch_conversation_messages(
    account: dict, conversation: dict, *, page_size: int = 20,
    max_pages: int = 2, cutoff_ms: int = 0, timeout: float = 20.0,
) -> list[dict]:
    """只拉一个会话的增量消息（301），不碰 2043 整包。"""
    import douyin_im_direct as d

    cookie = d._read_cookies(account)
    env = d._env_for(account)
    user_agent = str(env.get("ua") or api.DEFAULT_USER_AGENT)
    self_id = self_id_for(account)
    if not self_id:
        raise api.DouyinImApiError("缺少 self_id，无法走增量通道")

    cid = str(conversation.get("conversation_id") or "")
    ctype = int(conversation.get("conversation_type") or 1)
    short = 0
    try:
        short = int(conversation.get("conversation_short_id") or 0)
    except (TypeError, ValueError):
        short = 0

    collected: dict[str, dict] = {}
    cursor = 0
    for _page in range(max(1, int(max_pages))):
        payload = b"".join((
            api._pb_bytes(1, cid),
            api._pb_int(2, ctype),
            api._pb_int(3, short),
            api._pb_int(4, 1),
            api._pb_int(5, cursor),
            api._pb_int(6, max(1, int(page_size))),
        ))
        body = api._build_request(
            api.CONVERSATION_MESSAGES_COMMAND, api.CONVERSATION_MESSAGES_COMMAND,
            payload, int(time.time() * 1000) % 2_000_000_000, 0,
            session_id=self_id, profile=api.PROFILE_PCIM, env=env,
        )
        raw = d._post(api.CONVERSATION_MESSAGES_URL, body, cookie, user_agent, timeout)
        inner = _unwrap(raw, api.CONVERSATION_MESSAGES_COMMAND)
        if not inner:
            break
        fields = api._pb_fields(inner)
        oldest = 0
        for blob in api._all(fields, 1):
            try:
                message = api._decode_message(bytes(blob), self_id)
            except ValueError:
                continue
            if not message:
                continue
            stamp = int(message.get("created_time_ms") or 0)
            if stamp and (not oldest or stamp < oldest):
                oldest = stamp
            identity = str(message.get("external_message_id") or "")
            if identity:
                collected[identity] = message
        has_more = bool(int(api._first(fields, 3, 0) or 0))
        next_cursor = int(api._first(fields, 2, 0) or 0)
        if cutoff_ms and oldest and oldest <= cutoff_ms:
            break
        if not has_more or next_cursor == cursor:
            break
        cursor = next_cursor

    messages = list(collected.values())
    messages.sort(key=api.message_order_key)
    return messages


def build_scan_conversation(
    account: dict, conversation_ids: list[str], *, page_size: int = 20,
    max_pages: int = 2, timeout: float = 20.0,
) -> dict | None:
    """推送信号 → 只拉这些会话的增量，产出一份 ``_scan_douyin`` 同构 rows。

    任一环节不成立（会话不在库里 / self_id 缺失 / 接口报错）就返回 ``None``，
    调用方退回整包直连——宁可多下 3 MB，也不能漏消息。
    """
    import douyin_dm_sync as ds
    import dm_cursor
    import dm_ops

    targets = [str(item) for item in (conversation_ids or []) if str(item).strip()]
    if not targets:
        return None
    started = time.monotonic()
    account_name = ds._account_name(account)
    placeholders = ",".join("?" for _ in targets)
    try:
        with dm_ops.get_conn() as conn:
            rows_db = conn.execute(
                f"""SELECT external_user_id, nickname, external_conversation_id,
                           conversation_type, conversation_short_id, peer_user_id
                      FROM dm_contacts
                     WHERE platform='抖音' AND account=?
                       AND external_conversation_id IN ({placeholders})""",
                (account_name, *targets),
            ).fetchall()
        known = {str(row["external_conversation_id"]): dict(row) for row in rows_db}
    except Exception:
        return None
    if not known:
        return None

    cursor = dm_cursor.load_cursor("抖音", str(account.get("id") or "")[:64])
    cutoff_ms = 0
    stamp_text = str(cursor.get("lastMessageAt") or "")
    if ds._TS_PATTERN.match(stamp_text):
        try:
            cutoff_ms = int(
                time.mktime(time.strptime(stamp_text, "%Y-%m-%d %H:%M:%S")) * 1000
            )
        except (ValueError, OverflowError):
            cutoff_ms = 0

    rows: list[dict] = []
    fetched = 0
    for conversation_id in targets:
        contact = known.get(conversation_id)
        if not contact:
            continue
        try:
            messages = fetch_conversation_messages(
                account, {
                    "conversation_id": conversation_id,
                    "conversation_type": contact.get("conversation_type"),
                    "conversation_short_id": contact.get("conversation_short_id"),
                },
                page_size=page_size, max_pages=max_pages,
                cutoff_ms=cutoff_ms, timeout=timeout,
            )
        except Exception as exc:
            logger.info("增量拉取失败 会话={} 原因={}", conversation_id[:24], exc)
            return None
        fetched += 1
        if not messages:
            continue
        history = ds._api_history_entries(messages)
        if not history:
            continue
        latest = messages[-1]
        nickname = ds._clean_text(contact.get("nickname"), 120)
        latest_text = ds._clean_text(latest.get("text"), 300)
        if not latest_text and latest.get("media_type"):
            latest_text = ds._unavailable_media_text(latest["media_type"])
        rows.append({
            # cid 直接用库里的 external_user_id，保证身份连续
            "cid": str(contact.get("external_user_id") or ""),
            "dom_cid": "",
            "name": nickname,
            "name_visible": bool(nickname),
            "avatar": "",
            "display_time": ds._clean_text(latest.get("sent_at"), 40),
            "preview": latest_text,
            "sent_at": ds._clean_text(latest.get("sent_at"), 40),
            "time_source": "douyin_im_push",
            "message_type": int(latest.get("message_type") or 0),
            "is_from_me": latest.get("direction") == "outbound",
            "is_recalled": False,
            "is_group": int(contact.get("conversation_type") or 1) != 1,
            "is_stranger": False,
            "unread": 0,
            "history": history,
            "history_source": "im_api",
            "api_conversation_id": conversation_id,
            "conversation_type": int(contact.get("conversation_type") or 1),
            "conversation_short_id": str(contact.get("conversation_short_id") or ""),
            "peer_user_id": str(contact.get("peer_user_id") or ""),
        })

    timings = {
        "transport": "im_api_push",
        "conversations_requested": len(targets),
        "conversations_fetched": fetched,
        "history_attempted": len(rows),
        "history_loaded": len(rows),
        "total_ms": int((time.monotonic() - started) * 1000),
    }
    if not rows:
        # 有信号但没新消息：返回空 rows 让上层照常收尾（不联网重下整包）
        return {"rows": [], "scanned": 0, "timings": timings}
    return {"rows": rows, "scanned": len(rows), "timings": timings}
