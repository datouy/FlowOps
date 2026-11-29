# -*- coding: utf-8 -*-
"""抖音 creator 通道私信客户端（按 蚁小二 4.14.22 逆向实现，纯 Python）。

⚠️ 注意：此模块**未接入主流程**。实测发现：
   - 真实聊天页走的是 `imapi.douyin.com`（pc-im 协议），见 `douyin_im_api.py`
   - 此模块实现的是蚁小二的 `imapi.snssdk.com`（creator 通道），依赖
     localStorage 里的 `security-sdk/s_sdk_sign_data_key/token`
   - 云策账号登录后只生成 `web_protect`（不生成 `/token`），所以这条通道对
     当前账号是死路。保留此模块作为两条通道的对照参考。

与 ``douyin_im_api.py``（pc-im 通道）的关键区别——这些正是群聊/单聊发不出去的根因：

1. 域名是 ``https://imapi.snssdk.com``（不是 ``imapi.douyin.com``）
2. 请求信封必须带 security-sdk 三件套 + 签名：
   * field 4  ``token``        = localStorage ticket
   * field 23 ``ts_sign``      = localStorage ts_sign
   * field 24 ``sdk_cert``     = base64(client_cert)
   * field 25 ``reuqest_sign`` = ECDSA-SHA256(ec_privateKey, 固定签名串)
   （字段名按原实现的拼写 reuqest_sign，服务端按字段号 25 读取）
3. content 必须带 ``"aweType":774``，否则文本消息落不进会话（群聊表现为"发不出去"）
4. 发送 ack 判定只看：``status_code == 0`` 且 ``body.send_message_body.server_message_id`` 有值
5. 群聊 conversation_type = 2，单聊 = 1；短 id 是 64 位整数，全程用字符串/int 保存，禁止 JSON 精度丢失

HTTP 由 Python 直连（``requests``），cookie 从 Playwright context 取，所以：
Cookie 的同源性（creator.douyin.com 会话 + .douyin.com 根域）由浏览器登录态保证，
Origin/Referer 由本模块显式设置。
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from datetime import datetime
from typing import Any

import requests
from loguru import logger

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    _HAS_CRYPTO = True
except Exception:  # pragma: no cover
    _HAS_CRYPTO = False

IMAPI_BASE = "https://imapi.snssdk.com"
SEND_URL = f"{IMAPI_BASE}/v1/message/send"
INIT_V2_URL = f"{IMAPI_BASE}/v2/message/get_by_user_init"
IN_CONVERSATION_URL = f"{IMAPI_BASE}/v1/message/get_by_conversation"
PER_USER_URL = f"{IMAPI_BASE}/v1/message/get_by_user"

SDK_VERSION = "0.7.2-fix.1"
BUILD_NUMBER = "2f4951d:fix/douyin-creator-fix"
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)

LS_CRYPT = "security-sdk/s_sdk_crypt_sdk"
LS_PRI = "security-sdk/s_sdk_pri_key"
LS_TOKEN = "security-sdk/s_sdk_sign_data_key/token"
LS_PROTECT = "security-sdk/s_sdk_sign_data_key/web_protect"

# cmd -> (sequence_id, inbox_type, path)
_CMD = {
    100: (10259, 0, SEND_URL),
    200: (10044, 1, PER_USER_URL),
    203: (10001, 1, INIT_V2_URL),
    301: (10086, 0, IN_CONVERSATION_URL),
}

# 与蚁小二保持一致的固定 sequence；按请求数递增也可，这里固定更贴近原实现
_SEQUENCE = {100: 10259, 200: 10044, 203: 10001, 301: 10086}


class CreatorImError(RuntimeError):
    """抖音 creator 通道业务错误。"""


# --------------------------------------------------------------------------- #
# protobuf（字段号全部来自逆向，与蚁小二逐字节一致）
# --------------------------------------------------------------------------- #
def _varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = value & 0x7F
        value >>= 7
        if value:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _pb_int(number: int, value: int) -> bytes:
    return _varint((number << 3) | 0) + _varint(value)


def _pb_bytes(number: int, value: bytes | str) -> bytes:
    if isinstance(value, str):
        value = value.encode("utf-8")
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def _pb_map(number: int, values: dict[str, str]) -> bytes:
    out = bytearray()
    for key, value in values.items():
        entry = _pb_bytes(1, key) + _pb_bytes(2, value)
        out += _varint((number << 3) | 2) + _varint(len(entry)) + entry
    return bytes(out)


def _pb_repeated_int(number: int, values: list[int]) -> bytes:
    out = bytearray()
    for value in values:
        out += _varint((number << 3) | 0) + _varint(value)
    return bytes(out)


def _parse_fields(data: bytes) -> list[tuple[int, int, Any]]:
    """返回 (field_number, wire_type, value)。value：varint→int，bytes→bytes。"""
    fields: list[tuple[int, int, Any]] = []
    offset = 0
    length = len(data)
    while offset < length:
        tag, offset = _read_varint(data, offset)
        number = tag >> 3
        wire = tag & 7
        if wire == 0:
            value, offset = _read_varint(data, offset)
            fields.append((number, wire, value))
        elif wire == 2:
            size, offset = _read_varint(data, offset)
            fields.append((number, wire, data[offset:offset + size]))
            offset += size
        elif wire == 1:
            fields.append((number, wire, data[offset:offset + 8]))
            offset += 8
        elif wire == 5:
            fields.append((number, wire, data[offset:offset + 4]))
            offset += 4
        else:
            break
    return fields


def _read_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while True:
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return value, offset
        shift += 7


def _first(fields: list[tuple[int, int, Any]], number: int, default: Any = None) -> Any:
    for field, _wire, value in fields:
        if field == number:
            return value
    return default


def _all(fields: list[tuple[int, int, Any]], number: int) -> list[Any]:
    return [value for field, _wire, value in fields if field == number]


def _text(value: Any, limit: int = 4000) -> str:
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            value = value.decode("utf-8", "replace")
    return str(value)[:limit] if value is not None else ""


# --------------------------------------------------------------------------- #
# 密钥解析 + 签名
# --------------------------------------------------------------------------- #
def _unwrap(raw: Any, depth: int = 0) -> Any:
    """逐层剥掉 ``{"data": "<json 字符串>"}`` 外壳。"""
    if depth > 4 or raw is None:
        return raw
    if isinstance(raw, dict):
        if "data" in raw and len(raw) == 1:
            return _unwrap(raw["data"], depth + 1)
        return raw
    if isinstance(raw, str):
        try:
            return _unwrap(json.loads(raw), depth + 1)
        except (TypeError, ValueError):
            try:
                return _unwrap(json.loads(__import__("urllib.parse", fromlist=["unquote"]).unquote(raw)), depth + 1)
            except Exception:
                return raw
    return raw


def parse_sdk_keys(local_storage: dict[str, str]) -> dict:
    """从 localStorage 提取私钥 / ticket / ts_sign / client_cert。"""
    pri_raw = local_storage.get(LS_PRI) or local_storage.get(LS_CRYPT)
    tok_raw = local_storage.get(LS_TOKEN) or local_storage.get(LS_PROTECT)

    ec_private_key = ""
    if pri_raw:
        value = _unwrap(pri_raw)
        if isinstance(value, str):
            ec_private_key = value.strip()
        elif isinstance(value, dict):
            ec_private_key = str(value.get("ec_privateKey") or value.get("ecPrivatekey") or "").strip()

    ts_sign = ticket = ""
    client_cert = ""
    if tok_raw:
        value = _unwrap(tok_raw)
        if isinstance(value, dict):
            ts_sign = str(value.get("ts_sign") or "")
            ticket = str(value.get("ticket") or value.get("ticket_str") or "")
            client_cert = value.get("client_cert") or ""

    sdk_cert = ""
    if client_cert:
        if isinstance(client_cert, (list, tuple)):
            sdk_cert = base64.b64encode(bytes(client_cert)).decode("ascii")
        else:
            s = str(client_cert)
            if s.startswith("MII") and len(s) % 4 == 0:
                sdk_cert = s.replace("\r", "").replace("\n", "")
            else:
                sdk_cert = base64.b64encode(s.encode("utf-8")).decode("ascii")

    return {
        "ec_private_key": ec_private_key,
        "ts_sign": ts_sign,
        "ticket": ticket,
        "sdk_cert": sdk_cert,
    }


def sign_im(keys: dict, text: str, conversation_id: str, short_id: str) -> dict:
    """私信发送签名。

    ``text`` 必须是 **JSON 转义后的内层文本**（即 ``json.dumps(原文)[1:-1]``），
    与 ``send_text`` 里 body.content 严格一致。转义只发生一次、只发生在这里的调用方。
    读接口用空文本，只返回 token/ts_sign/sdk_cert（不带 req_sign）。
    """
    result = {
        "token": keys["ticket"],
        "ts_sign": keys["ts_sign"],
        "sdk_cert": keys["sdk_cert"],
    }
    if not text:
        return result
    if not keys["ec_private_key"]:
        raise CreatorImError("缺少 ec_privateKey，无法为私信签名（账号需重新打开 creator.douyin.com 生成 security-sdk）")
    content = (
        'content={"text":"' + text + '","aweType":774}'
        f"&conversation_id={conversation_id}&conversation_short_id={short_id}"
    )
    result["req_sign"] = _ecdsa_sign(keys["ec_private_key"], content)
    result["req_content"] = content
    return result


def _json_escape(text: str) -> str:
    """把文本转成 JSON 字符串内部体（去掉首尾引号），与 body.content 严格一致。"""
    return json.dumps(text, ensure_ascii=False)[1:-1]


def _ecdsa_sign(pem: str, content: str) -> str:
    if not _HAS_CRYPTO:
        raise CreatorImError("缺少 cryptography 依赖，无法签名")
    private_key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    signature = private_key.sign(content.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
    return base64.b64encode(signature).decode("ascii")


# --------------------------------------------------------------------------- #
# 请求构造
# --------------------------------------------------------------------------- #
def _encode_send_message_body(body: dict) -> bytes:
    out = bytearray()
    out += _pb_bytes(1, body["conversation_id"])
    out += _pb_int(2, int(body["conversation_type"]))
    out += _pb_int(3, int(body["conversation_short_id"]))
    out += _pb_bytes(4, body["content"])
    out += _pb_map(5, body.get("ext") or {})
    out += _pb_int(6, int(body.get("message_type") or 7))
    if body.get("ticket"):
        out += _pb_bytes(7, body["ticket"])
    if body.get("client_message_id"):
        out += _pb_bytes(8, body["client_message_id"])
    mentioned = body.get("mentioned_users") or []
    if mentioned:
        out += _pb_repeated_int(9, [int(x) for x in mentioned])
    return bytes(out)


def _encode_init_v2_body(body: dict) -> bytes:
    out = bytearray()
    out += _pb_int(1, int(body.get("cursor") or 0))
    if body.get("new_user") is not None:
        out += _pb_int(2, int(body["new_user"]))
    if body.get("init_sub_type") is not None:
        out += _pb_int(3, int(body["init_sub_type"]))
    if body.get("conv_limit") is not None:
        out += _pb_int(4, int(body["conv_limit"]))
    if body.get("msg_limit") is not None:
        out += _pb_int(5, int(body["msg_limit"]))
    return bytes(out)


def _encode_in_conversation_body(body: dict) -> bytes:
    out = bytearray()
    out += _pb_bytes(1, body["conversation_id"])
    out += _pb_int(2, int(body["conversation_type"]))
    out += _pb_int(3, int(body["conversation_short_id"]))
    if body.get("direction") is not None:
        out += _pb_int(4, int(body["direction"]))
    if body.get("anchor_index") is not None:
        out += _pb_int(5, int(body["anchor_index"]))
    if body.get("limit") is not None:
        out += _pb_int(6, int(body["limit"]))
    return bytes(out)


def _encode_per_user_body(body: dict) -> bytes:
    out = bytearray()
    out += _pb_int(1, int(body.get("cursor") or 0))
    if body.get("limit") is not None:
        out += _pb_int(2, int(body["limit"]))
    return bytes(out)


def _encode_request_body(body: dict) -> bytes:
    out = bytearray()
    if "send_message_body" in body and body["send_message_body"]:
        out += _pb_bytes(100, _encode_send_message_body(body["send_message_body"]))
    if "messages_per_user_init_v2_body" in body and body["messages_per_user_init_v2_body"]:
        out += _pb_bytes(203, _encode_init_v2_body(body["messages_per_user_init_v2_body"]))
    if "messages_in_conversation_body" in body and body["messages_in_conversation_body"]:
        out += _pb_bytes(301, _encode_in_conversation_body(body["messages_in_conversation_body"]))
    if "messages_per_user_body" in body and body["messages_per_user_body"]:
        out += _pb_bytes(200, _encode_per_user_body(body["messages_per_user_body"]))
    return bytes(out)


def _encode_request(request: dict) -> bytes:
    """与蚁小二 encodeRequest 逐字节一致（headers 最后写出）。"""
    out = bytearray()
    if request.get("cmd") is not None:
        out += _pb_int(1, int(request["cmd"]))
    if request.get("sequence_id") is not None:
        out += _pb_int(2, int(request["sequence_id"]))
    if request.get("sdk_version") is not None:
        out += _pb_bytes(3, request["sdk_version"])
    if request.get("token") is not None:
        out += _pb_bytes(4, request["token"])
    if request.get("refer") is not None:
        out += _pb_int(5, int(request["refer"]))
    if request.get("inbox_type") is not None:
        out += _pb_int(6, int(request["inbox_type"]))
    if request.get("build_number") is not None:
        out += _pb_bytes(7, request["build_number"])
    if request.get("body") is not None:
        out += _pb_bytes(8, _encode_request_body(request["body"]))
    if request.get("device_id") is not None:
        out += _pb_bytes(9, str(request["device_id"]))
    if request.get("device_platform") is not None:
        out += _pb_bytes(11, request["device_platform"])
    if request.get("auth_type") is not None:
        out += _pb_int(18, int(request["auth_type"]))
    if request.get("biz") is not None:
        out += _pb_bytes(21, request["biz"])
    if request.get("access") is not None:
        out += _pb_bytes(22, request["access"])
    if request.get("ts_sign") is not None:
        out += _pb_bytes(23, request["ts_sign"])
    if request.get("sdk_cert") is not None:
        out += _pb_bytes(24, request["sdk_cert"])
    if request.get("reuqest_sign") is not None:
        out += _pb_bytes(25, request["reuqest_sign"])
    if request.get("headers"):
        for key, value in request["headers"].items():
            entry = _pb_bytes(1, key) + _pb_bytes(2, value)
            out += _varint((15 << 3) | 2) + _varint(len(entry)) + entry
    return bytes(out)


def _decode_conversation(blob: bytes) -> dict:
    fields = _parse_fields(blob)
    core_blob = _first(fields, 50, b"")
    core = _parse_fields(core_blob) if core_blob else []
    participants_blob = _first(fields, 6, b"")
    participants: list[dict] = []
    if participants_blob:
        page = _parse_fields(participants_blob)
        for pblob in _all(page, 1):
            pf = _parse_fields(pblob)
            participants.append({
                "user_id": str(_first(pf, 1, "")),
                "role": int(_first(pf, 3, 0) or 0),
                "alias": _text(_first(pf, 4), 200),
                "sec_uid": _text(_first(pf, 5), 200),
            })
    conv_type = int(_first(fields, 3, 0) or 0)
    peer_user_id = ""
    if conv_type == 1 and participants:
        peer_user_id = str(participants[1].get("user_id") or "") if len(participants) > 1 else str(participants[0].get("user_id") or "")
    return {
        "conversation_id": _text(_first(fields, 1), 200),
        "conversation_short_id": str(_first(fields, 2, "")),
        "conversation_type": conv_type,
        "ticket": _text(_first(fields, 4), 4000),
        "participants_count": int(_first(fields, 7, 0) or 0),
        "is_participant": bool(_first(fields, 8, False)),
        "name": _text(_first(core, 5), 200),
        "icon": _text(_first(core, 7), 2000),
        "desc": _text(_first(core, 6), 500),
        "participants": participants,
        "peer_user_id": peer_user_id,
    }


def _decode_init_v2_response(raw: bytes) -> dict:
    outer = _parse_fields(raw)
    status_code = int(_first(outer, 3, 0) or 0)
    error_desc = _text(_first(outer, 4), 300)
    conversations: list[dict] = []
    messages: list[dict] = []
    next_cursor = ""
    has_more = False
    body_blob = _first(outer, 6, b"")
    if body_blob:
        body_fields = _parse_fields(body_blob)
        init_blob = _first(body_fields, 203, b"")
        if init_blob:
            init = _parse_fields(init_blob)
            for blob in _all(init, 2):
                conversations.append(_decode_conversation(blob))
            for blob in _all(init, 1):
                messages.append(_decode_message(blob))
            next_cursor = str(_first(init, 4, ""))
            has_more = bool(_first(init, 5, False))
    return {
        "status_code": status_code,
        "error_desc": error_desc,
        "conversations": conversations,
        "messages": messages,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


def _decode_message(blob: bytes) -> dict:
    fields = _parse_fields(blob)
    content = _text(_first(fields, 8), 4000)
    text = ""
    try:
        parsed = json.loads(content)
        text = str(parsed.get("text") or parsed.get("tips") or parsed.get("description") or "")
    except (TypeError, ValueError):
        text = content
    return {
        "conversation_id": _text(_first(fields, 1), 200),
        "conversation_short_id": str(_first(fields, 5, "")),
        "conversation_type": int(_first(fields, 2, 0) or 0),
        "server_message_id": str(_first(fields, 3, "")),
        "message_type": int(_first(fields, 6, 0) or 0),
        "sender": str(_first(fields, 7, "")),
        "sec_sender": _text(_first(fields, 14), 200),
        "text": text,
        "content_raw": content,
        "create_time": str(_first(fields, 10, "")),
    }


def _decode_response(raw: bytes) -> dict:
    outer = _parse_fields(raw)
    status_code = int(_first(outer, 3, 0) or 0)
    error_desc = _text(_first(outer, 4), 300)
    body_blob = _first(outer, 6, b"")
    body: dict[str, Any] = {}
    if body_blob:
        body_fields = _parse_fields(body_blob)
        send_blob = _first(body_fields, 100, b"")
        if send_blob:
            send_fields = _parse_fields(send_blob)
            body["send_message_body"] = {
                "server_message_id": str(_first(send_fields, 1, "")),
                "extra_info": _text(_first(send_fields, 2), 500),
                "status": int(_first(send_fields, 3, 0) or 0),
                "client_message_id": _text(_first(send_fields, 4), 200),
                "check_code": str(_first(send_fields, 5, "")),
                "check_message": _text(_first(send_fields, 6), 500),
            }
    return {
        "cmd": int(_first(outer, 1, 0) or 0),
        "status_code": status_code,
        "error_desc": error_desc,
        "body": body,
    }


# --------------------------------------------------------------------------- #
# 客户端
# --------------------------------------------------------------------------- #
class CreatorImClient:
    """在 creator 页面上取登录态，Python 直连 imapi.snssdk.com。"""

    def __init__(self, page, *, user_agent: str = DEFAULT_UA, timeout: float = 20.0):
        self.page = page
        self.user_agent = user_agent
        self.timeout = timeout
        self._keys: dict | None = None
        self._cookie: str | None = None

    async def _load_credentials(self) -> dict:
        """从浏览器取 cookie + localStorage security-sdk 密钥。"""
        if self._keys is not None and self._cookie is not None:
            return {"keys": self._keys, "cookie": self._cookie}

        # localStorage 密钥（值长，用全量快照避免逐 key 往返）
        local_storage = await self.page.evaluate(
            """() => {
                const out = {};
                for (let i = 0; i < localStorage.length; i++) {
                    const k = localStorage.key(i);
                    if (!k) continue;
                    const v = localStorage.getItem(k);
                    if (v != null) out[k] = v;
                }
                return out;
            }"""
        )
        local_storage = local_storage or {}

        # cookie：creator.douyin.com + .douyin.com + .snssdk.com
        try:
            cookies = await self.page.context.cookies()
        except Exception:
            cookies = []
        pairs: list[str] = []
        for cookie in cookies:
            domain = str(cookie.get("domain") or "")
            if not (domain.endswith("douyin.com") or domain.endswith("snssdk.com")):
                continue
            name = cookie.get("name")
            value = cookie.get("value")
            if name:
                pairs.append(f"{name}={value}")
        cookie_str = "; ".join(pairs)

        keys = parse_sdk_keys(local_storage)
        self._keys = keys
        self._cookie = cookie_str
        return {"keys": keys, "cookie": cookie_str}

    def _http_headers(self) -> dict:
        return {
            "referer": "https://creator.douyin.com",
            "Origin": "https://creator.douyin.com",
            "cookie": self._cookie or "",
            "Content-Type": "application/x-protobuf",
            "User-Agent": self.user_agent,
            "Accept-Encoding": "identity",
        }

    def _post_sync(self, url: str, body: bytes) -> bytes:
        resp = requests.post(
            url,
            data=body,
            headers=self._http_headers(),
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise CreatorImError(f"imapi 请求失败 HTTP {resp.status_code}")
        return resp.content

    async def _post(self, url: str, body: bytes) -> bytes:
        return await asyncio.to_thread(self._post_sync, url, body)

    async def _call(self, cmd: int, payload_body: dict, *, sign_text: str = "",
                    conversation_id: str = "", short_id: str = "") -> dict:
        cred = await self._load_credentials()
        keys = cred["keys"]
        if not keys["ticket"]:
            raise CreatorImError(
                "缺少 ticket：localStorage 无 security-sdk/s_sdk_sign_data_key/token"
                "（需在 creator.douyin.com 页面内重新生成 security-sdk）"
            )
        sequence_id, inbox_type, path = _CMD[cmd]
        signed = sign_im(keys, sign_text, conversation_id, short_id)

        request = {
            "headers": {"aid_new": "2906", "app_name": "douyin_creator"},
            "body": payload_body,
            "cmd": cmd,
            "sequence_id": _SEQUENCE[cmd],
            "refer": 3,
            "token": signed["token"],
            "device_id": "0",
            "sdk_version": SDK_VERSION,
            "build_number": BUILD_NUMBER,
            "inbox_type": inbox_type,
            "device_platform": "douyin_creator",
            "auth_type": 3,
            "biz": "douyin_creator",
            "access": "web_sdk",
            "sdk_cert": signed["sdk_cert"],
            "ts_sign": signed["ts_sign"],
        }
        if signed.get("req_sign"):
            request["reuqest_sign"] = signed["req_sign"]

        raw = await self._post(path, _encode_request(request))
        if not raw:
            raise CreatorImError("imapi 返回空响应（cookie 失效或被风控拦截）")
        decoded = _decode_response(raw)
        if decoded["status_code"] == 8:
            raise CreatorImError("抖音登录态失效（status_code=8），需重新授权")
        return decoded

    # ---- 业务接口 ----
    async def list_conversations(self, cursor: int = 0, limit: int = 100) -> dict:
        """会话列表（cmd 203）：返回 conversations + next_cursor/has_more。"""
        return await self.list_conversations_raw(cursor=cursor, limit=limit)

    async def list_conversations_raw(self, cursor: int = 0, limit: int = 100) -> dict:
        cred = await self._load_credentials()
        keys = cred["keys"]
        if not keys["ticket"]:
            raise CreatorImError("缺少 ticket，无法拉取会话列表")
        sequence_id, inbox_type, path = _CMD[203]
        signed = sign_im(keys, "", "", "")
        request = {
            "headers": {"aid_new": "2906", "app_name": "douyin_creator"},
            "body": {"messages_per_user_init_v2_body": {"cursor": cursor, "conv_limit": limit, "msg_limit": 20}},
            "cmd": 203,
            "sequence_id": _SEQUENCE[203],
            "refer": 3,
            "token": signed["token"],
            "device_id": "0",
            "sdk_version": SDK_VERSION,
            "build_number": BUILD_NUMBER,
            "inbox_type": inbox_type,
            "device_platform": "douyin_creator",
            "auth_type": 3,
            "biz": "douyin_creator",
            "access": "web_sdk",
            "sdk_cert": signed["sdk_cert"],
            "ts_sign": signed["ts_sign"],
        }
        raw = await self._post(path, _encode_request(request))
        if not raw:
            raise CreatorImError("会话列表返回空响应")
        decoded = _decode_init_v2_response(raw)
        if decoded["status_code"] != 0:
            raise CreatorImError(f"拉取会话列表失败：{decoded['error_desc'] or decoded['status_code']}")
        return decoded

    async def resolve_conversation(
        self, conversation_id: str = "", nickname: str = "", peer_user_id: str = "",
        max_pages: int = 20,
    ) -> dict | None:
        """反查会话（拿 conversation_short_id）。优先用 conversation_id 精确匹配。"""
        target_id = str(conversation_id or "")
        cursor = 0
        for _ in range(max_pages):
            page = await self.list_conversations_raw(cursor=cursor)
            for conv in page.get("conversations") or []:
                cid = str(conv.get("conversation_id") or "")
                if target_id and cid == target_id:
                    return conv
                if peer_user_id and str(conv.get("peer_user_id") or "") == peer_user_id:
                    return conv
                if nickname and str(conv.get("name") or "") == nickname:
                    return conv
            if not page.get("has_more") or not page.get("next_cursor"):
                break
            cursor = int(page.get("next_cursor") or 0)
        return None

    async def send_text(
        self,
        *,
        conversation_id: str,
        conversation_short_id: str | int,
        conversation_type: int = 0,
        text: str,
        client_message_id: str,
        dry_run: bool = False,
    ) -> dict:
        """发送文本消息，返回与现有 douyin_im_api 兼容的结果结构。"""
        if not conversation_id:
            raise CreatorImError("缺少抖音原始会话 ID（conversation_id）")
        if conversation_short_id in (None, "", 0, "0"):
            raise CreatorImError(
                "缺少 conversation_short_id：抖音发送接口必须同时带 conversation_id 与 "
                "conversation_short_id，只有 dy-group-xxx 不够"
            )
        text = str(text or "")
        if not text.strip():
            raise CreatorImError("回复内容不能为空")

        conversation_id = str(conversation_id)
        short_id = str(conversation_short_id)
        # 群聊 type=2，单聊 type=1；调用方没传就按 id 前缀推断
        if int(conversation_type or 0) == 0:
            conversation_type = 2 if conversation_id.startswith("dy-group-") else 1

        escaped = _json_escape(text)
        content = '{"text":"' + escaped + '","aweType":774}'
        body = {
            "conversation_id": conversation_id,
            "conversation_type": int(conversation_type),
            "conversation_short_id": short_id,
            "content": content,
            "ext": {"s:mentioned_users": "", "s:client_message_id": client_message_id},
            "message_type": 7,
            "client_message_id": client_message_id,
        }

        if dry_run:
            cred = await self._load_credentials()
            keys = cred["keys"]
            if not keys["ec_private_key"]:
                raise CreatorImError("缺少 ec_privateKey，无法签名（dry_run）")
            sign_im(keys, escaped, conversation_id, short_id)
            return {
                "dry_run": True,
                "conversation_id": conversation_id,
                "conversation_type": int(conversation_type),
                "conversation_short_id": short_id,
                "content": content,
                "transport": "douyin-creator-im",
            }

        cred = await self._load_credentials()
        keys = cred["keys"]
        # ticket 塞进 send_message_body（逆向：ticket 字段复用外层 token）
        body["ticket"] = keys["ticket"]

        decoded = await self._call(
            100,
            {"send_message_body": body},
            sign_text=escaped,
            conversation_id=conversation_id,
            short_id=short_id,
        )
        if decoded["status_code"] != 0:
            raise CreatorImError(
                f"抖音拒绝发送：{decoded['error_desc'] or decoded['status_code']}"
            )
        send_body = (decoded.get("body") or {}).get("send_message_body") or {}
        server_message_id = str(send_body.get("server_message_id") or "")
        if not server_message_id:
            raise CreatorImError(
                f"发送未获平台确认：{send_body.get('check_message') or '未返回 server_message_id'}"
            )
        resp_client_id = str(send_body.get("client_message_id") or "") or client_message_id
        return {
            "delivery_status": "sent",
            "platform_message_id": server_message_id,
            "client_message_id": resp_client_id,
            "sent_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ack_source": "creator_im",
            "ack_status": 0,
            "transport": "douyin-creator-im",
            "conversation_id": conversation_id,
            "conversation_type": int(conversation_type),
            "conversation_short_id": short_id,
        }
