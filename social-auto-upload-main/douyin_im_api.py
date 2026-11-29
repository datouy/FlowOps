# -*- coding: utf-8 -*-
"""Douyin IM API client used by DM synchronization and confirmed text sends.

The creator center talks to imapi.douyin.com with Protobuf bodies.  The page
owns the short-lived request credentials, so requests are executed inside the
already authenticated Playwright page. Reads and sends share the same session;
send success always requires the server response's business acknowledgement.
"""
from __future__ import annotations

import base64
import hashlib
import json
import time
from datetime import datetime
from typing import Any, Iterable
from urllib.parse import urlsplit


IMAPI_BASE = "https://imapi.douyin.com"
# 2026-11 实测：/v1/conversation/list (2006) 已废弃，页面 0 次调用。
# 真实首屏走 /v1/message/get_message_by_init (2043)，会话详情走
# /v2/conversation/get_info_list (610)，历史走 /v1/message/get_by_conversation (301)。
CONVERSATION_LIST_URL = f"{IMAPI_BASE}/v1/conversation/list"
MESSAGE_INIT_URL = f"{IMAPI_BASE}/v1/message/get_message_by_init"
CONVERSATION_INFO_URL = f"{IMAPI_BASE}/v2/conversation/get_info_list"
CONVERSATION_MESSAGES_URL = f"{IMAPI_BASE}/v1/message/get_by_conversation"
STRANGER_CONVERSATION_LIST_URL = f"{IMAPI_BASE}/v1/stranger/get_conversation_list"
STRANGER_MESSAGES_URL = f"{IMAPI_BASE}/v1/stranger/get_messages"

CONVERSATION_LIST_COMMAND = 2006
MESSAGE_INIT_COMMAND = 2043
CONVERSATION_INFO_COMMAND = 610
CONVERSATION_MESSAGES_COMMAND = 301
STRANGER_CONVERSATION_LIST_COMMAND = 1000
STRANGER_CONVERSATION_LIST_COMMAND_FALLBACK = 8002
STRANGER_MESSAGES_COMMAND = 8010
CONVERSATION_TICKET_COMMAND = 2005
MESSAGE_SEND_COMMAND = 100
CONVERSATION_TICKET_URL = f"{IMAPI_BASE}/v1/conversation/get_ticket"
MESSAGE_SEND_URL = f"{IMAPI_BASE}/v1/message/send"

# 两套外层信封，均从真实抓包还原（tools/out/douyin_im_capture-latest.json）。
# PC-IM 通道：几乎所有会话/消息接口；Creator 通道：2043 首屏与 2006 旧接口。
PROFILE_PCIM = {
    "proto_version": "0.1.8",
    "branch": "0d50935:feat/pc-im-group",
    "app_name": "douyin_pc",
    "version_code": "360000",
    "send_session": True,
    "full_headers": True,
}
PROFILE_CREATOR = {
    "proto_version": "0.2.0",
    "branch": "0f64c47:feat/pc-im",
    "app_name": "douyin_creator",
    "version_code": "",
    "send_session": False,
    "full_headers": False,
}
SESSION_AID = "2906"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
)


TEXT_MESSAGE_TYPES = {7, 700}
IMAGE_MESSAGE_TYPES = {3, 77}
VIDEO_MESSAGE_TYPES = {8}
SHARE_MESSAGE_TYPES = {114}


class DouyinImApiError(RuntimeError):
    """A safe, user-facing error raised by the private-message API client."""


def _encode_varint(value: int) -> bytes:
    number = max(0, int(value or 0))
    result = bytearray()
    while number >= 0x80:
        result.append((number & 0x7F) | 0x80)
        number >>= 7
    result.append(number)
    return bytes(result)


def _read_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while offset < len(data):
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, offset
        shift += 7
        if shift > 70:
            break
    raise ValueError("invalid protobuf varint")


def _pb_int(number: int, value: int) -> bytes:
    return _encode_varint((int(number) << 3) | 0) + _encode_varint(value)


def _pb_bytes(number: int, value: bytes | str) -> bytes:
    payload = value.encode("utf-8") if isinstance(value, str) else bytes(value)
    return (
        _encode_varint((int(number) << 3) | 2)
        + _encode_varint(len(payload))
        + payload
    )


def _pb_map(number: int, values: dict[str, str]) -> bytes:
    return b"".join(
        _pb_bytes(number, _pb_bytes(1, key) + _pb_bytes(2, value))
        for key, value in values.items()
    )


def _pb_fields(data: bytes) -> list[tuple[int, int, Any]]:
    """Decode the protobuf wire subset used by the Douyin IM endpoint."""
    result: list[tuple[int, int, Any]] = []
    offset = 0
    while offset < len(data):
        key, offset = _read_varint(data, offset)
        number, wire_type = key >> 3, key & 7
        if not number:
            raise ValueError("invalid protobuf field number")
        if wire_type == 0:
            value, offset = _read_varint(data, offset)
        elif wire_type == 1:
            end = offset + 8
            if end > len(data):
                raise ValueError("truncated protobuf fixed64")
            value = data[offset:end]
            offset = end
        elif wire_type == 2:
            size, offset = _read_varint(data, offset)
            end = offset + size
            if end > len(data):
                raise ValueError("truncated protobuf field")
            value = data[offset:end]
            offset = end
        elif wire_type == 5:
            end = offset + 4
            if end > len(data):
                raise ValueError("truncated protobuf fixed32")
            value = data[offset:end]
            offset = end
        else:
            raise ValueError(f"unsupported protobuf wire type {wire_type}")
        result.append((number, wire_type, value))
    return result


def _first(fields: Iterable[tuple[int, int, Any]], number: int, default: Any = None) -> Any:
    return next((value for field, _wire, value in fields if field == number), default)


def _all(fields: Iterable[tuple[int, int, Any]], number: int) -> list[Any]:
    return [value for field, _wire, value in fields if field == number]


def _text(value: Any, limit: int = 4000) -> str:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return ""
    return str(value or "").replace("\u200b", "").replace("\ufeff", "").strip()[:limit]


def _kv(name: str, value: str | bytes) -> bytes:
    """field15 的 header 键值对：{1: name, 2: value}。"""
    return _pb_bytes(1, name) + _pb_bytes(2, value)


_PLATFORM_LABELS = {"macos": "MacIntel", "windows": "Win32", "linux": "Linux x86_64"}


def _fingerprint_env(fingerprint: dict | None) -> dict:
    """从账号指纹取 field15 需要的稳定环境值。

    ``context_options`` 只把 viewport 传给 Playwright，没传 screen / timezone，
    所以页面 ``window.screen`` 报的是宿主真实尺寸，和指纹里的 1536x864 不一致。
    这里直接以指纹为准，保证同一账号每次请求字节一致。
    """
    if not fingerprint:
        return {}
    screen = fingerprint.get("screen") or {}
    platform = str(fingerprint.get("platform") or "")
    return {
        "ua": str(fingerprint.get("user_agent") or ""),
        "lang": str(fingerprint.get("locale") or ""),
        "platform": _PLATFORM_LABELS.get(platform, ""),
        "w": int(screen.get("width") or 0),
        "h": int(screen.get("height") or 0),
        "tz": str(fingerprint.get("timezone_id") or ""),
    }


def _frames_headers(session_id: str, app_name: str, env: dict | None) -> list[bytes]:
    """构造 field15 的 16 个 header，顺序与真实抓包一致。

    ``browser_platform`` / ``screen_*`` / ``timezone_name`` 必须来自指纹，
    不能读宿主环境，否则换机器就漂移。
    """
    data = env or {}
    user_agent = str(data.get("ua") or DEFAULT_USER_AGENT)
    name, _, version = user_agent.partition("/")
    return [
        _kv("session_aid", SESSION_AID),
        _kv("session_did", session_id),
        _kv("app_name", app_name),
        _kv("priority_region", "cn"),
        _kv("user_agent", user_agent),
        _kv("cookie_enabled", "true" if data.get("cookie", True) else "false"),
        _kv("browser_language", str(data.get("lang") or "zh-CN")),
        _kv("browser_platform", str(data.get("platform") or "MacIntel")),
        _kv("browser_name", name or "Mozilla"),
        _kv("browser_version", version),
        _kv("browser_online", "true" if data.get("online", True) else "false"),
        _kv("screen_width", str(int(data.get("w") or 1536))),
        _kv("screen_height", str(int(data.get("h") or 864))),
        _kv("referer", ""),
        _kv("timezone_name", str(data.get("tz") or "Asia/Shanghai")),
        _kv("is-retry", "0"),
    ]


def _build_request(
    outer_command: int, request_field: int, payload: bytes, sequence: int,
    request_status: int = 0,
    *,
    session_id: str = "",
    user_agent: str = "",
    profile: dict | None = None,
    env: dict | None = None,
) -> bytes:
    """构造 imapi 外层信封。

    字段来源是 2026-11 的真实抓包，不是猜的：

    * field 3  协议版本：pc-im 为 ``0.1.8``，creator 为 ``0.2.0``
    * field 6  各端点不同（列表类 0，动作类 1）
    * field 7  分支串：``0d50935:feat/pc-im-group`` / ``0f64c47:feat/pc-im``
    * field 9  会话设备号（之前恒为空，是接口被拒/返回空的主要原因）
    * field 11 应用名：``douyin_pc`` / ``douyin_creator``
    * field 14 版本号：``360000``
    * field 15  headers：session_aid/session_did/app_name/region/UA/...

    浏览器仍然负责 Cookie、msToken 与签名头（fetch 在同源页面内执行），
    这里只补 protobuf 内层的身份字段。
    """
    conf = profile or PROFILE_PCIM
    app_name = str(conf.get("app_name") or "douyin_pc")
    parts = [
        _pb_int(1, outer_command),
        _pb_int(2, sequence),
        _pb_bytes(3, str(conf.get("proto_version") or "0.1.8")),
        _pb_bytes(4, b""),
        _pb_int(5, 3),
        _pb_int(6, request_status),
        _pb_bytes(7, str(conf.get("branch") or "")),
        _pb_bytes(8, _pb_bytes(request_field, payload)),
        _pb_bytes(9, session_id if conf.get("send_session") else b""),
        _pb_bytes(11, app_name),
    ]
    version_code = str(conf.get("version_code") or "")
    if version_code:
        parts.append(_pb_bytes(14, version_code))
    if conf.get("full_headers"):
        for header in _frames_headers(session_id, app_name, env):
            parts.append(_pb_bytes(15, header))
    else:
        parts.extend((
            _pb_bytes(15, _kv("aid_new", b"")),
            _pb_bytes(15, _kv("app_name", app_name)),
            _pb_bytes(15, _kv("is-retry", "0")),
        ))
    parts.extend((
        _pb_int(18, 1),
        _pb_bytes(21, "douyin_creator"),
        _pb_bytes(22, "web_sdk"),
    ))
    return b"".join(parts)


def _parse_json_blob(value: bytes) -> Any:
    text = _text(value, 200000)
    if not text:
        return {}
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text


def _walk_json(value: Any) -> Iterable[Any]:
    yield value
    if isinstance(value, dict):
        for child in value.values():
            yield from _walk_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_json(child)


def _url_candidates(value: Any) -> list[str]:
    urls: list[str] = []
    for child in _walk_json(value):
        if not isinstance(child, str):
            continue
        candidate = child.strip()
        if candidate.startswith("//"):
            candidate = "https:" + candidate
        if not candidate.startswith(("http://", "https://")):
            continue
        try:
            parsed = urlsplit(candidate)
        except ValueError:
            continue
        if not parsed.netloc or "/aweme-avatar/" in parsed.path.lower():
            continue
        if parsed.path.rstrip("/").rsplit("/", 1)[-1].lower() in {"undefined", "null"}:
            continue
        if candidate not in urls:
            urls.append(candidate)
    return urls


def _lookup_nested_text(value: Any, keys: tuple[str, ...]) -> str:
    if isinstance(value, dict):
        for key in keys:
            current = value.get(key)
            if isinstance(current, str) and current.strip():
                return current.strip()
        for child in value.values():
            found = _lookup_nested_text(child, keys)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _lookup_nested_text(child, keys)
            if found:
                return found
    return ""


def _message_text(message_type: int, content: Any) -> str:
    if isinstance(content, str):
        candidate = content.strip()
        return candidate if candidate and not candidate.startswith(("{", "[")) else ""
    if not isinstance(content, dict):
        return ""

    direct = _lookup_nested_text(content, ("text",))
    if direct:
        return direct

    # System instructions are not a human message.  Type 1 in the creator IM
    # protocol is commonly used for tips such as follow-before-reply notices.
    tip = _lookup_nested_text(content, ("tips", "instruction", "instruction_text"))
    if message_type == 1 and tip:
        return ""

    if message_type in SHARE_MESSAGE_TYPES or message_type not in TEXT_MESSAGE_TYPES:
        event = _lookup_nested_text(content, (
            "msgHint", "subject_title", "push_internal_object_title",
            "description", "title",
        ))
        title = _lookup_nested_text(content, ("content_title",))
        if event and title and event not in title:
            return f"{event}：{title}"
        if event and event not in {"分享", "内容", "消息"}:
            return event
        if title and title not in {"分享", "内容", "消息"}:
            return title
    return ""


def _message_media(message_type: int, content: Any) -> dict[str, str]:
    urls = _url_candidates(content)
    if not urls:
        return {}
    if isinstance(content, dict):
        thumb = _lookup_nested_text(content, (
            "content_thumb", "cover_url", "thumb_url", "poster_url",
        ))
    else:
        thumb = ""
    if thumb.startswith("//"):
        thumb = "https:" + thumb
    media_type = ""
    if message_type in VIDEO_MESSAGE_TYPES:
        media_type = "video"
    elif message_type in IMAGE_MESSAGE_TYPES:
        media_type = "image"
    elif message_type == 5:
        media_type = "sticker"
    if not media_type:
        return {}
    preferred = [
        url for url in urls
        if not thumb or url != thumb
    ]
    return {
        "media_type": media_type,
        "media_url": preferred[0] if preferred else "",
        "media_thumb_url": thumb if thumb.startswith(("http://", "https://")) else urls[0],
    }


def _decode_message(raw: bytes, self_id: str = "") -> dict | None:
    fields = _pb_fields(raw)
    conversation_id = _text(_first(fields, 1), 160)
    conversation_type = int(_first(fields, 2, 0) or 0)
    server_id = _text(_first(fields, 3), 160)
    conversation_index = _text(_first(fields, 4, 0), 160)
    short_id = _first(fields, 5, 0)
    message_type = int(_first(fields, 6, 0) or 0)
    sender = _text(_first(fields, 7), 160)
    content = _parse_json_blob(_first(fields, 8, b""))
    ext: dict[str, str] = {}
    for ext_raw in _all(fields, 9):
        try:
            ext_fields = _pb_fields(ext_raw)
        except ValueError:
            continue
        ext[_text(_first(ext_fields, 1), 200)] = _text(_first(ext_fields, 2), 4000)
    create_time = int(_first(fields, 10, 0) or 0)
    order_in_conversation = _text(_first(fields, 13, 0), 160)
    index_in_conversation_v2 = _text(_first(fields, 17, 0), 160)
    if create_time and create_time < 10_000_000_000:
        create_time *= 1000
    text_value = _message_text(message_type, content)
    media = _message_media(message_type, content)
    if not text_value and not media:
        return None
    if message_type == 1 and not media:
        return None
    stamp = ""
    if create_time:
        try:
            stamp = datetime.fromtimestamp(create_time / 1000).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            stamp = ""
    external_id = "dy-im-" + hashlib.sha1(
        f"{conversation_id}|{server_id}|{create_time}|{message_type}".encode("utf-8")
    ).hexdigest()[:32]
    item = {
        "conversation_id": conversation_id,
        "conversation_type": conversation_type,
        "conversation_short_id": int(short_id or 0),
        "server_message_id": server_id,
        "platform_sequence": (
            index_in_conversation_v2 or order_in_conversation
            or conversation_index or server_id
        ),
        "client_message_id": ext.get("s:client_message_id", ""),
        "external_message_id": external_id,
        "message_type": message_type,
        "sender": sender,
        "self_id": self_id,
        "direction": "outbound" if self_id and sender == self_id else "inbound",
        "sent_at": stamp,
        "created_time_ms": create_time,
        "text": text_value[:4000],
        "raw_type": "message",
    }
    item.update(media)
    return item


def message_order_key(message: dict) -> tuple[int, int, int, str]:
    """Order by Douyin's conversation sequence, then its timestamp."""
    sequence = str(
        message.get("platform_sequence")
        or message.get("order_in_conversation")
        or message.get("index_in_conversation_v2")
        or message.get("server_message_id")
        or ""
    )
    try:
        sequence_number = int(sequence)
    except (TypeError, ValueError):
        sequence_number = 0
    try:
        created = int(message.get("created_time_ms") or 0)
    except (TypeError, ValueError):
        created = 0
    return (
        0 if sequence_number else 1,
        sequence_number,
        created,
        str(message.get("external_message_id") or ""),
    )


def decode_send_ack(data: bytes, *, envelope: bool = False) -> dict:
    """Decode a send response and expose only verified platform status."""
    raw = bytes(data or b"")
    if not raw:
        return {"verified": False, "reason": "empty response"}
    try:
        fields = _pb_fields(raw)
        if envelope:
            response_blob = _first(fields, 6, b"")
            if not response_blob:
                return {"verified": False, "reason": "missing response envelope"}
            response_fields = _pb_fields(response_blob)
            raw = (
                _first(response_fields, MESSAGE_SEND_COMMAND, b"")
                or (response_fields[0][2] if len(response_fields) == 1 else b"")
            )
            if not raw:
                return {"verified": False, "reason": "missing send response body"}
            fields = _pb_fields(raw)
        raw_status = _first(fields, 3, None)
        status = int(raw_status) if raw_status is not None else -1
        server_message_id = _text(_first(fields, 1, 0), 160)
        client_message_id = _text(_first(fields, 4), 160)
        check_message = _text(_first(fields, 6), 500)
        extra = _text(_first(fields, 2), 1000)
        reason = check_message or extra
        platform_code = 0
        if check_message:
            try:
                payload = json.loads(check_message)
            except (TypeError, ValueError):
                payload = {}
            if isinstance(payload, dict):
                try:
                    platform_code = int(payload.get("status_code") or 0)
                except (TypeError, ValueError):
                    platform_code = 0
                message_text = _lookup_nested_text(payload, (
                    "tips", "status_message", "status_msg", "message",
                ))
                if message_text:
                    reason = message_text
                elif platform_code == 8610:
                    reason = (
                        "平台暂不允许给该用户发私信（8610）："
                        "多为对方未回关/未回复过你、陌生私信额度用满或账号权重不足；"
                        "需等对方先回复，重复重试无效"
                    )
                elif platform_code:
                    reason = f"平台拒绝发送（错误码 {platform_code}）"
        effective_status = platform_code or status
        return {
            "verified": effective_status == 0 and bool(server_message_id),
            "status": effective_status,
            "platform_message_id": server_message_id,
            "client_message_id": client_message_id,
            "reason": reason,
        }
    except (ValueError, TypeError) as exc:
        return {"verified": False, "reason": f"invalid response: {exc}"}


def _profile_name_from_blob(raw: bytes) -> str:
    try:
        fields = _pb_fields(raw)
    except ValueError:
        fields = []
    for _number, wire_type, value in fields:
        if wire_type != 2:
            continue
        parsed = _parse_json_blob(value)
        if isinstance(parsed, dict):
            name = _lookup_nested_text(parsed, ("nickname", "nick_name", "user_name"))
            if name:
                return name
        try:
            nested = _pb_fields(value)
        except ValueError:
            continue
        for nested_number, nested_wire, nested_value in nested:
            if nested_wire != 2:
                continue
            parsed = _parse_json_blob(nested_value)
            if isinstance(parsed, dict):
                name = _lookup_nested_text(parsed, ("nickname", "nick_name", "user_name"))
                if name:
                    return name
    return ""


def _decode_normal_conversation(raw: bytes, self_id: str) -> dict:
    fields = _pb_fields(raw)
    conversation_id = _text(_first(fields, 1), 160)
    short_id = int(_first(fields, 2, 0) or 0)
    conversation_type = int(_first(fields, 3, 0) or 0)
    participant_ids: list[str] = []
    participant_sec_uids: dict[str, str] = {}
    for participant_list_raw in _all(fields, 6):
        try:
            participant_list = _pb_fields(participant_list_raw)
        except ValueError:
            continue
        for participant_raw in _all(participant_list, 1):
            try:
                participant = _pb_fields(participant_raw)
            except ValueError:
                continue
            user_id = _text(_first(participant, 1), 160)
            sec_uid = _text(_first(participant, 5), 180)
            if user_id and user_id not in participant_ids:
                participant_ids.append(user_id)
            if user_id and sec_uid:
                participant_sec_uids[user_id] = sec_uid
    peer_id = next((value for value in participant_ids if value != self_id), "")
    if not peer_id and conversation_id.startswith("0:1:"):
        parts = conversation_id.split(":")
        if len(parts) >= 3:
            peer_id = parts[2]
    profile_name = ""
    # 旧结构把资料放 field 20；实测 2026-11 的会话对象放在 field 50/51。
    for blob in [*_all(fields, 20), *_all(fields, 50), *_all(fields, 51)]:
        profile_name = profile_name or _profile_name_from_blob(bytes(blob))
    recent = []
    for message_raw in _all(fields, 80):
        message = _decode_message(message_raw, self_id)
        if message:
            recent.append(message)
    latest_time_ms = max(
        (int(message.get("created_time_ms") or 0) for message in recent),
        default=0,
    )
    core_raw = _first(fields, 50, b"")
    if core_raw:
        try:
            core_fields = _pb_fields(core_raw)
            core_time = int(_first(core_fields, 4, 0) or 0)
            if core_time and core_time < 10_000_000_000:
                core_time *= 1000
            latest_time_ms = max(latest_time_ms, core_time)
        except ValueError:
            pass
    return {
        "conversation_id": conversation_id,
        "conversation_short_id": short_id,
        "conversation_type": conversation_type,
        "ticket": _text(_first(fields, 4), 4000),
        "participant_ids": participant_ids,
        "participant_sec_uids": participant_sec_uids,
        "peer_user_id": peer_id,
        "peer_sec_uid": participant_sec_uids.get(peer_id, ""),
        "nickname": profile_name,
        # 实测 field 10 是序列号/水位（4055、10950 这种），不是未读数。
        # 真实未读与最新时间由 _split_init_payload 按该会话的消息重算。
        "unread": 0,
        "is_group": len(participant_ids) > 2 or int(_first(fields, 7, 0) or 0) > 2,
        "is_stranger": False,
        "recent_messages": recent,
        "latest_time_ms": latest_time_ms,
    }


def _decode_stranger_conversation(raw: bytes, self_id: str) -> dict:
    fields = _pb_fields(raw)
    recent_message = None
    message_raw = _first(fields, 3, b"")
    if message_raw:
        recent_message = _decode_message(message_raw, self_id)
    if not recent_message:
        raw_message = _pb_fields(message_raw) if message_raw else []
        recent_message = {
            "conversation_id": _text(_first(raw_message, 1), 160),
            "conversation_short_id": int(_first(raw_message, 5, 0) or 0),
            "conversation_type": int(_first(raw_message, 2, 0) or 0),
            "created_time_ms": int(_first(raw_message, 10, 0) or 0),
        }
    user_ids: list[str] = []
    user_sec_uids: dict[str, str] = {}
    for user_raw in _all(fields, 5):
        try:
            user_fields = _pb_fields(user_raw)
        except ValueError:
            continue
        user_id = _text(_first(user_fields, 1), 160)
        sec_uid = _text(_first(user_fields, 5), 180)
        if user_id and user_id not in user_ids:
            user_ids.append(user_id)
        if user_id and sec_uid:
            user_sec_uids[user_id] = sec_uid
    conversation_id = str(recent_message.get("conversation_id") or "")
    peer_id = next((value for value in user_ids if value != self_id), "")
    if not peer_id:
        sender = str(recent_message.get("sender") or "")
        if sender and sender != self_id:
            peer_id = sender
    if not peer_id and conversation_id.startswith("0:1:"):
        parts = conversation_id.split(":")
        if len(parts) >= 3:
            peer_id = parts[2]
    return {
        "conversation_id": conversation_id,
        "conversation_short_id": int(recent_message.get("conversation_short_id") or 0),
        "conversation_type": int(recent_message.get("conversation_type") or 0),
        "participant_ids": user_ids,
        "participant_sec_uids": user_sec_uids,
        "peer_user_id": peer_id,
        "peer_sec_uid": user_sec_uids.get(peer_id, ""),
        "nickname": "",
        "unread": int(_first(fields, 1, 0) or 0),
        "is_group": len(user_ids) > 2,
        "is_stranger": True,
        "recent_messages": [recent_message] if recent_message else [],
        "latest_time_ms": int(recent_message.get("created_time_ms") or 0) if recent_message else 0,
    }


class DouyinImClient:
    """Execute signed-by-page, read-only IM requests from a Playwright page."""

    def __init__(self, page, *, fingerprint: dict | None = None):
        self.page = page
        self.fingerprint = fingerprint or {}
        self.sequence = 10000
        self.self_id = ""
        # field 9 需要的是设备号（= 页面 _finger_print_device_id / WS device_id），
        # 不是 self_id。取不到时接口会返回空列表，所以必须先解析。
        self.session_id = ""
        self.user_agent = ""
        self.env: dict = {}
        self._identity_ready = False

    async def ensure_identity(self) -> str:
        """解析 field 9 需要的会话设备号。

        实测 ``localStorage['_finger_print_device_id']`` 是 32 位十六进制，
        不是 device_id；真实 device_id 是响应 field 13（self_id）那个数字，
        抓包里第一次 2043 请求就是用空 field 9 拿到的。所以这里先发一次
        creator 通道的 2043 做 bootstrap，把 field 13 读出来。
        """
        if self._identity_ready:
            return self.session_id
        self._identity_ready = True
        try:
            env = await self.page.evaluate(
                """() => ({
                    ua: navigator.userAgent || '',
                    lang: navigator.language || '',
                    platform: navigator.platform || '',
                    w: (window.screen && screen.width) || 0,
                    h: (window.screen && screen.height) || 0,
                    online: navigator.onLine !== false,
                    cookie: navigator.cookieEnabled !== false,
                    tz: (() => { try {
                        return Intl.DateTimeFormat().resolvedOptions().timeZone || '';
                    } catch (e) { return ''; } })(),
                })"""
            )
        except Exception:
            env = {}
        merged = dict(env) if isinstance(env, dict) else {}
        # 指纹优先：屏幕/平台/时区必须稳定，页面读到的可能被宿主环境带偏。
        for key, value in _fingerprint_env(self.fingerprint).items():
            if value:
                merged[key] = value
        self.env = merged
        self.user_agent = str(self.env.get("ua") or "")
        if not self.session_id:
            try:
                await self._request(
                    MESSAGE_INIT_URL, MESSAGE_INIT_COMMAND, MESSAGE_INIT_COMMAND,
                    _pb_int(2, 0), profile=PROFILE_CREATOR, request_status=1,
                )
            except DouyinImApiError:
                pass
        return self.session_id

    async def _request(
        self, url: str, outer_command: int, request_field: int, payload: bytes,
        *, response_field: int | None = None, request_status: int = 0,
        profile: dict | None = None,
    ) -> tuple[Any, list[tuple[int, int, Any]]]:
        self.sequence += 1
        request = _build_request(
            outer_command, request_field, payload, self.sequence, request_status,
            session_id=self.session_id,
            user_agent=self.user_agent,
            profile=profile,
            env=self.env,
        )
        result = await self.page.evaluate("""async ({url, body}) => {
            const binary = atob(body);
            const bytes = new Uint8Array(binary.length);
            for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
            try {
                const response = await fetch(url, {
                    method: 'POST',
                    credentials: 'include',
                    cache: 'no-store',
                    headers: {'content-type': 'application/x-protobuf'},
                    body: bytes,
                });
                const buffer = await response.arrayBuffer();
                const data = new Uint8Array(buffer);
                let encoded = '';
                const chunk = 0x8000;
                for (let i = 0; i < data.length; i += chunk) {
                    encoded += String.fromCharCode.apply(null, data.subarray(i, i + chunk));
                }
                return {ok: response.ok, status: response.status, body: btoa(encoded)};
            } catch (error) {
                return {ok: false, status: 0, error: String(error && error.message || error)};
            }
        }""", {
            "url": url,
            "body": base64.b64encode(request).decode("ascii"),
        })
        if not isinstance(result, dict):
            raise DouyinImApiError("抖音私信接口返回了无法识别的结果")
        if not result.get("ok"):
            reason = _text(result.get("error"), 160) or f"HTTP {result.get('status')}"
            raise DouyinImApiError(f"抖音私信接口请求失败：{reason}")
        try:
            raw = base64.b64decode(str(result.get("body") or ""))
            if raw.lstrip().startswith(b"{"):
                payload = json.loads(raw.decode("utf-8"))
                base_resp = payload.get("BaseResp") or payload.get("base_resp") or {}
                reason = _text(
                    base_resp.get("StatusMessage") or base_resp.get("StatusMsg")
                    or payload.get("message"), 300,
                )
                raise DouyinImApiError(reason or "抖音接口返回业务错误")
            outer = _pb_fields(raw)
        except DouyinImApiError:
            raise
        except Exception as exc:
            raise DouyinImApiError("抖音私信接口响应解析失败") from exc
        status_code = int(_first(outer, 3, 0) or 0)
        if status_code:
            error_desc = _text(_first(outer, 4), 200) or f"状态码 {status_code}"
            raise DouyinImApiError(f"抖音私信接口返回错误：{error_desc}")
        self_id = _text(_first(outer, 13), 160)
        if self_id:
            self.self_id = self_id
            if not self.session_id:
                # 兜底：本账号实测 device_id 与 self_id 同值，缺失时至少能发出去。
                self.session_id = self_id
        response_blob = _first(outer, 6, b"")
        payload_value: Any = b""
        if response_blob:
            try:
                response_fields = _pb_fields(response_blob)
                payload_value = _first(
                    response_fields, response_field or request_field, b"",
                )
                # A few stranger endpoints wrap a nearby command id.  Using the
                # sole nested payload is unambiguous and also handles that case.
                if not payload_value and len(response_fields) == 1:
                    payload_value = response_fields[0][2]
            except ValueError as exc:
                raise DouyinImApiError("抖音私信接口响应结构已变化") from exc
        return payload_value, outer

    async def list_conversations(self, limit: int = 100, page_size: int = 50) -> list[dict]:
        """读会话列表。

        2026-11 实测 ``/v1/conversation/list``(2006) 已废弃、页面 0 次调用。
        真实首屏是 ``/v1/message/get_message_by_init``(2043)，用 **creator 通道 +
        inner ``{2:0}``** 一次返回全量（会话 + 消息）。``{1:cursor,2:3}`` 的
        pc-im 变体只回 4 字节，不要用。
        """
        bundle = await self.fetch_init_bundle()
        conversations = bundle["conversations"]
        if conversations:
            return conversations[:limit]
        return await self._list_conversations_legacy(limit, page_size)

    async def fetch_init_bundle(self) -> dict:
        """一次拉回首屏：``{"conversations": [...], "messages": [...]}``。

        响应结构（实测）::

            payload.field1 = bundle
            bundle.field1  = 会话对象（field1=conversation_id, field2=short_id,
                                      field3=type, field6=参与者...）
            bundle.field2  = 消息对象（field1=conversation_id, field3=server_id,
                                      field6=message_type, field7=sender,
                                      field8=JSON 正文, field10=毫秒时间戳）

        消息里的 ``field10`` 是真实毫秒时间戳，这正是 DOM 抓取拿不到的东西。
        """
        await self.ensure_identity()
        try:
            body, _outer = await self._request(
                MESSAGE_INIT_URL, MESSAGE_INIT_COMMAND, MESSAGE_INIT_COMMAND,
                _pb_int(2, 0), profile=PROFILE_CREATOR, request_status=1,
            )
        except DouyinImApiError:
            return {"conversations": [], "messages": []}
        if not body:
            return {"conversations": [], "messages": []}
        return _split_init_payload(bytes(body), self.self_id)

    async def _list_conversations_legacy(
        self, limit: int = 100, page_size: int = 50,
    ) -> list[dict]:
        """旧接口回退（2006），字段与老版本一致。"""
        await self.ensure_identity()
        result: list[dict] = []
        cursor = 0
        seen_cursors: set[int] = set()
        while len(result) < limit and cursor not in seen_cursors:
            seen_cursors.add(cursor)
            payload = b"".join((
                _pb_int(1, 1),
                _pb_int(2, cursor),
                _pb_int(3, 1),
                _pb_int(4, min(page_size, limit - len(result))),
                _pb_int(5, 0),
                _pb_int(6, 0),
                _pb_int(8, 0),
                _pb_int(10, 0),
            ))
            body, _outer = await self._request(
                CONVERSATION_LIST_URL, CONVERSATION_LIST_COMMAND,
                CONVERSATION_LIST_COMMAND, payload,
                profile=PROFILE_CREATOR, request_status=1,
            )
            if not body:
                break
            fields = _pb_fields(body)
            for raw in _all(fields, 1):
                try:
                    conversation = _decode_normal_conversation(raw, self.self_id)
                except ValueError:
                    continue
                if conversation.get("conversation_id"):
                    result.append(conversation)
                if len(result) >= limit:
                    break
            has_more = bool(int(_first(fields, 2, 0) or 0))
            next_cursor = int(_first(fields, 3, 0) or 0)
            if not has_more or next_cursor == cursor:
                break
            cursor = next_cursor
        return result[:limit]

    async def list_stranger_conversations(
        self, limit: int = 100, page_size: int = 50,
    ) -> list[dict]:
        await self.ensure_identity()
        result: list[dict] = []
        cursor = 0
        seen_cursors: set[int] = set()
        command = STRANGER_CONVERSATION_LIST_COMMAND
        while len(result) < limit and cursor not in seen_cursors:
            seen_cursors.add(cursor)
            payload = b"".join((
                _pb_int(1, cursor),
                _pb_int(2, min(page_size, limit - len(result))),
                _pb_int(3, 1),
            ))
            try:
                body, outer = await self._request(
                    STRANGER_CONVERSATION_LIST_URL, 1001, command, payload,
                    response_field=1000 if command == 1000 else command,
                    request_status=1, profile=PROFILE_PCIM,
                )
            except DouyinImApiError:
                if command == STRANGER_CONVERSATION_LIST_COMMAND_FALLBACK:
                    raise
                command = STRANGER_CONVERSATION_LIST_COMMAND_FALLBACK
                seen_cursors.clear()
                cursor = 0
                continue
            if not body:
                break
            fields = _pb_fields(body)
            for raw in _all(fields, 4):
                try:
                    conversation = _decode_stranger_conversation(raw, self.self_id)
                except ValueError:
                    continue
                if conversation.get("conversation_id"):
                    result.append(conversation)
                if len(result) >= limit:
                    break
            has_more = bool(int(_first(fields, 2, 0) or 0))
            next_cursor = int(_first(fields, 1, 0) or 0)
            if not has_more or next_cursor == cursor:
                break
            cursor = next_cursor
        return result[:limit]

    async def fetch_messages(
        self, conversation: dict, *, cutoff_ms: int = 0,
        max_pages: int = 40, page_size: int = 50,
    ) -> list[dict]:
        await self.ensure_identity()
        cursor = 0
        seen_cursors: set[int] = set()
        seen_messages: dict[str, dict] = {}
        for _page in range(max(1, int(max_pages or 1))):
            if cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
            payload = b"".join((
                _pb_bytes(1, str(conversation.get("conversation_id") or "")),
                _pb_int(2, int(conversation.get("conversation_type") or 1)),
                _pb_int(3, int(conversation.get("conversation_short_id") or 0)),
                _pb_int(4, 1),
                _pb_int(5, cursor),
                _pb_int(6, page_size),
            ))
            body, _outer = await self._request(
                CONVERSATION_MESSAGES_URL, CONVERSATION_MESSAGES_COMMAND,
                CONVERSATION_MESSAGES_COMMAND, payload,
                profile=PROFILE_PCIM, request_status=0,
            )
            if not body:
                break
            fields = _pb_fields(body)
            oldest_ms = 0
            for raw in _all(fields, 1):
                try:
                    message = _decode_message(raw, self.self_id)
                except ValueError:
                    continue
                if not message:
                    continue
                stamp = int(message.get("created_time_ms") or 0)
                if stamp and (not oldest_ms or stamp < oldest_ms):
                    oldest_ms = stamp
                identity = str(message.get("external_message_id") or "")
                if identity:
                    seen_messages[identity] = message
            has_more = bool(int(_first(fields, 3, 0) or 0))
            next_cursor = int(_first(fields, 2, 0) or 0)
            if cutoff_ms and oldest_ms and oldest_ms <= cutoff_ms:
                break
            if not has_more or next_cursor == cursor:
                break
            cursor = next_cursor
        messages = list(seen_messages.values())
        if cutoff_ms:
            messages = [
                message for message in messages
                if not message.get("created_time_ms")
                or int(message["created_time_ms"]) >= cutoff_ms
            ]
        messages.sort(key=message_order_key)
        return messages

    async def get_conversation_ticket(self, conversation: dict) -> str:
        """Fetch the short-lived ticket required by the message/send endpoint."""
        existing_ticket = _text(conversation.get("ticket"), 4000)
        if existing_ticket:
            return existing_ticket
        await self.ensure_identity()
        conversation_type = int(conversation.get("conversation_type") or 1)
        short_id = int(conversation.get("conversation_short_id") or 0)
        peer_id = str(conversation.get("peer_user_id") or "")
        to_id = int(peer_id) if conversation_type == 1 and peer_id.isdigit() else 0
        payload = b"".join((
            _pb_int(1, 3),  # TICKET_TYPE_WEB
            _pb_int(2, conversation_type),
            _pb_int(4, to_id),
            _pb_int(5, short_id),
        ))
        body, _outer = await self._request(
            CONVERSATION_TICKET_URL, CONVERSATION_TICKET_COMMAND,
            CONVERSATION_TICKET_COMMAND, payload,
            profile=PROFILE_PCIM, request_status=0,
        )
        if not body:
            raise DouyinImApiError("抖音会话票据返回为空")
        fields = _pb_fields(body)
        ticket = _text(_first(fields, 1), 4000)
        if not ticket:
            raise DouyinImApiError("抖音会话票据解析失败")
        return ticket

    async def send_text(
        self, conversation: dict, text: str, client_message_id: str,
    ) -> dict:
        """Send one text message and require Douyin's business acknowledgement."""
        text = _text(text, 4000)
        client_message_id = _text(client_message_id, 160)
        if not text:
            raise DouyinImApiError("回复内容不能为空")
        if not client_message_id:
            raise DouyinImApiError("缺少客户端消息 ID")
        conversation_id = _text(conversation.get("conversation_id"), 200)
        if not conversation_id:
            raise DouyinImApiError("缺少抖音原始会话 ID")
        await self.ensure_identity()
        ticket = await self.get_conversation_ticket(conversation)
        # 2026-11 真实抓包：pc-im 文本消息 content 固定是
        # {"aweType":700,"type":0,"richTextInfos":[],"text":"..."}
        # ext 三个键：s:mentioned_users / s:client_message_id / s:stime
        send_time = str(round(time.time() * 1000, 1))
        payload = b"".join((
            _pb_bytes(1, conversation_id),
            _pb_int(2, int(conversation.get("conversation_type") or 1)),
            _pb_int(3, int(conversation.get("conversation_short_id") or 0)),
            _pb_bytes(4, json.dumps(
                {"aweType": 700, "type": 0, "richTextInfos": [], "text": text},
                ensure_ascii=False, separators=(",", ":"),
            )),
            _pb_map(5, {
                "s:mentioned_users": "",
                "s:client_message_id": client_message_id,
                "s:stime": send_time,
            }),
            _pb_int(6, 7),
            _pb_bytes(7, ticket),
            _pb_bytes(8, client_message_id),
        ))
        body, _outer = await self._request(
            MESSAGE_SEND_URL, MESSAGE_SEND_COMMAND, MESSAGE_SEND_COMMAND,
            payload, profile=PROFILE_PCIM, request_status=0,
        )
        if not body:
            raise DouyinImApiError("抖音发送接口返回为空")
        ack = decode_send_ack(body)
        if not ack["verified"]:
            reason = ack.get("reason") or f"发送状态 {ack.get('status')}"
            raise DouyinImApiError(f"抖音拒绝发送：{reason}")
        status = int(ack["status"])
        server_message_id = str(ack["platform_message_id"])
        response_client_id = str(ack.get("client_message_id") or "")
        if response_client_id and response_client_id != client_message_id:
            raise DouyinImApiError("抖音发送确认与客户端消息 ID 不一致")
        return {
            "delivery_status": "sent",
            "platform_message_id": server_message_id,
            "client_message_id": response_client_id or client_message_id,
            "sent_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ack_source": "im_api",
            "ack_status": status,
            "transport": "douyin-im-api",
        }

    async def fetch_stranger_messages(
        self, conversation: dict, *, max_pages: int = 10,
    ) -> list[dict]:
        await self.ensure_identity()
        short_id = int(conversation.get("conversation_short_id") or 0)
        if not short_id:
            return []
        payload = _pb_int(1, short_id) + _pb_int(2, 0)
        body, _outer = await self._request(
            STRANGER_MESSAGES_URL, 1002, STRANGER_MESSAGES_COMMAND, payload,
            response_field=1002, profile=PROFILE_PCIM, request_status=1,
        )
        if not body:
            return []
        fields = _pb_fields(body)
        messages: dict[str, dict] = {}
        for raw in _all(fields, 3):
            try:
                message = _decode_message(raw, self.self_id)
            except ValueError:
                continue
            if message and message.get("external_message_id"):
                messages[str(message["external_message_id"])] = message
        return sorted(messages.values(), key=message_order_key)


def _find_conversation_blobs(payload: bytes, limit: int = 500) -> list[bytes]:
    """从响应里递归找出会话对象。

    2043/610 这类端点的响应结构没有公开文档，但会话对象有一个稳定特征：
    field 1 是 ``0:1:<peer>:<self>`` 形式的会话 ID。这里按这个特征提取，
    不依赖外层包装层数。
    """
    found: list[bytes] = []

    def walk(data: bytes, depth: int) -> None:
        if depth > 6 or len(found) >= limit:
            return
        try:
            fields = _pb_fields(data)
        except ValueError:
            return
        for _number, wire, value in fields:
            if wire != 2:
                continue
            raw = bytes(value)
            if not raw:
                continue
            try:
                sub = _pb_fields(raw)
            except ValueError:
                continue
            if not sub:
                continue
            first = _first(sub, 1, b"")
            cid = ""
            if isinstance(first, bytes):
                try:
                    cid = first.decode("utf-8")
                except UnicodeDecodeError:
                    cid = ""
            if cid.startswith("0:1:") or cid.startswith("0:2:"):
                found.append(raw)
                continue
            walk(raw, depth + 1)

    walk(payload, 0)
    return found


def _split_init_payload(payload: bytes, self_id: str) -> dict:
    """把 2043 首屏拆成会话与消息。

    兼容两种包装：``payload.field1 = bundle``，或 payload 自己就是 bundle
    （直接含 field1=会话 / field2=消息）。
    """
    conversations: list[dict] = []
    messages: list[dict] = []
    seen_conversations: set[str] = set()

    def absorb_bundle(data: bytes, depth: int) -> None:
        if depth > 3:
            return
        try:
            fields = _pb_fields(data)
        except ValueError:
            return
        conv_items = _all(fields, 1)
        msg_items = _all(fields, 2)
        if conv_items and msg_items:
            for raw in conv_items:
                try:
                    conversation = _decode_normal_conversation(bytes(raw), self_id)
                except ValueError:
                    continue
                conversation_id = str(conversation.get("conversation_id") or "")
                if conversation_id and conversation_id not in seen_conversations:
                    seen_conversations.add(conversation_id)
                    conversations.append(conversation)
            for raw in msg_items:
                try:
                    message = _decode_message(bytes(raw), self_id)
                except ValueError:
                    continue
                if message:
                    messages.append(message)
            return
        for raw in conv_items:
            absorb_bundle(bytes(raw), depth + 1)

    try:
        top = _pb_fields(payload)
    except ValueError:
        return {"conversations": [], "messages": []}
    for raw in _all(top, 1):
        absorb_bundle(bytes(raw), 0)
    if not conversations and not messages:
        absorb_bundle(payload, 0)

    # 用该会话的首屏消息回填最新时间与未读：DOM 抓不到毫秒时间戳，这里能。
    by_conversation: dict[str, list[dict]] = {}
    for message in messages:
        by_conversation.setdefault(
            str(message.get("conversation_id") or ""), []
        ).append(message)
    for conversation in conversations:
        conversation_id = str(conversation.get("conversation_id") or "")
        related = by_conversation.get(conversation_id) or []
        if not related:
            continue
        related.sort(key=message_order_key)
        conversation["latest_time_ms"] = max(
            int(m.get("created_time_ms") or 0) for m in related
        )
        # 未读近似：最后一条我方消息之后的入站条数（无我方消息时按全部入站计）。
        last_outbound = 0
        for index, message in enumerate(related):
            if message.get("direction") == "outbound":
                last_outbound = index + 1
        conversation["unread"] = sum(
            1 for m in related[last_outbound:] if m.get("direction") == "inbound"
        )
        conversation["recent_messages"] = related[-5:]
    return {"conversations": conversations, "messages": messages}


def latest_message_time(conversation: dict) -> int:
    values = [
        int(message.get("created_time_ms") or 0)
        for message in conversation.get("recent_messages") or []
    ]
    return max(values or [0])


def parse_captured_response(raw: bytes) -> tuple[Any, list[tuple[int, int, Any]]]:
    """Small offline helper used by diagnostics and captured-response checks."""
    outer = _pb_fields(raw)
    response_blob = _first(outer, 6, b"")
    response_fields = _pb_fields(response_blob) if response_blob else []
    payload = response_fields[0][2] if len(response_fields) == 1 else {}
    return payload, outer
