# -*- coding: utf-8 -*-
"""本地签名服务 + 加固后的远端签名客户端。

为什么要有这个模块
------------------
蚁小二把"请求签名"做成了一个外部服务：客户端把 url / cookie 的 md5 /
signType 发到 ``http://qianming.yixiaoer.cn:5008/Sign/GetSign``，拿回签名再
去请求平台。问题不在"算法放服务端"，而在这三点：

1. **明文 HTTP**：签名请求里含着 cookie 摘要与业务参数，链路上可嗅探、可篡改；
2. **回包不校验**：中间人返回任意签名客户端也照用，等于签名可被替换；
3. **单点依赖**：签名服务挂了，所有平台的发布一起停摆。

本项目的架构本来就不需要它：适配器驱动的是**平台页面**，签名由平台前端自己
算（抖音私信里那份 ECDSA 也是本地算的，见 ``douyin_creator_im._ecdsa_sign``）。
所以这里的定位是：

* **默认走本地**：``register_local_signer(platform, fn)``，适配器直接调
  ``sign(platform, payload)``，零网络、零额外故障点；
* **远端只作兜底且必须加固**：强制 https（回环地址例外，方便本地调试）、
  请求带时间戳 + nonce + HMAC、**回包必须带 HMAC 且时间窗内**，任何一项
  不满足直接拒用，而不是"拿回来就用"。

口径：本模块**不实现任何平台的私有签名算法**（那是各适配器自己的事），
只提供"签名从哪来、怎么验"这一层。
"""
from __future__ import annotations

import hashlib
import hmac as hmac_lib
import json
import os
import threading
import time
import uuid
from typing import Any, Callable
from urllib.parse import urlparse

#: 回包时间戳允许的偏移（秒）：超过就认为是被重放的旧签名
REMOTE_CLOCK_SKEW_SECONDS = 300

#: 远端签名请求超时（秒）
REMOTE_TIMEOUT_SECONDS = 8.0

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}

_LOCAL_SIGNERS: dict[int, dict[str, Any]] = {}
_LOCK = threading.RLock()


class SigningError(RuntimeError):
    """没有可用签名器，或远端签名不满足安全约束。"""


# --------------------------------------------------------------- 本地签名器

def register_local_signer(
    platform: int | str,
    signer: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    name: str = "",
) -> None:
    """把一个本地签名实现挂到某平台。

    ``signer`` 接收 payload 字典，返回至少含 ``sign`` 字段的字典；
    抛异常表示签名失败，调用方按发布失败处理。
    """
    if not callable(signer):
        raise TypeError("signer 必须是可调用对象")
    key = int(platform)
    with _LOCK:
        _LOCAL_SIGNERS[key] = {"signer": signer, "name": name or f"local-{key}"}


def unregister_local_signer(platform: int | str) -> None:
    with _LOCK:
        _LOCAL_SIGNERS.pop(int(platform), None)


def local_platforms() -> list[int]:
    with _LOCK:
        return sorted(_LOCAL_SIGNERS)


def has_local_signer(platform: int | str) -> bool:
    try:
        key = int(platform)
    except (TypeError, ValueError):
        return False
    with _LOCK:
        return key in _LOCAL_SIGNERS


# --------------------------------------------------------------- 统一入口

def sign(
    platform: int | str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = REMOTE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """取一次签名：本地优先，其次加固后的远端，都没有就明确报错。"""
    key = int(platform)
    data = dict(payload or {})
    with _LOCK:
        entry = _LOCAL_SIGNERS.get(key)
    if entry is not None:
        result = entry["signer"](data) or {}
        if not isinstance(result, dict):
            raise SigningError(f"平台 {key} 的本地签名器返回了非字典结果")
        return {"platform": key, "source": "local", "signer": entry["name"], **result}

    url = str(os.environ.get("FLOWOPS_SIGN_URL") or "").strip()
    if not url:
        raise SigningError(
            f"平台 {key} 没有本地签名器，也没有配置 FLOWOPS_SIGN_URL；"
            "适配器应自行在本地完成签名"
        )
    return remote_sign(url, key, data, timeout=timeout)


# --------------------------------------------------------------- 远端签名

def _remote_secret() -> str:
    secret = str(os.environ.get("FLOWOPS_SIGN_KEY") or "")
    if not secret:
        raise SigningError("配置了 FLOWOPS_SIGN_URL 就必须同时配置 FLOWOPS_SIGN_KEY")
    return secret


def _check_remote_url(url: str) -> str:
    """远端签名地址必须是 https；回环地址允许 http（本地调试）。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https":
        return url
    if parsed.scheme == "http" and host in _LOOPBACK_HOSTS:
        return url
    raise SigningError(
        f"远端签名地址必须是 https（回环地址可用 http）：{parsed.scheme}://{host}"
    )


def _sign_body(secret: str, timestamp: str, nonce: str, body: bytes) -> str:
    message = f"{timestamp}.{nonce}.".encode("utf-8") + body
    return hmac_lib.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def remote_sign(
    url: str,
    platform: int,
    payload: dict[str, Any],
    *,
    timeout: float = REMOTE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """调用加固后的远端签名服务。

    请求：``POST <url>``，头带 ``X-FlowOps-Timestamp`` / ``X-FlowOps-Nonce`` /
    ``X-FlowOps-Signature: sha256=<hmac(ts.nonce.body)>``。
    回包：JSON ``{"sign": "...", "ts": <int>}``，响应体签名放在
    ``X-FlowOps-Signature``，且 ``ts`` 必须落在 :data:`REMOTE_CLOCK_SKEW_SECONDS`
    窗口内；校验不过直接抛 :class:`SigningError`，绝不把未验证的签名交出去。
    """
    import urllib.request

    target = _check_remote_url(url)
    secret = _remote_secret()
    timestamp = str(int(time.time()))
    nonce = uuid.uuid4().hex
    body = json.dumps(
        {"platform": int(platform), "payload": payload, "ts": int(timestamp)},
        ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    request = urllib.request.Request(
        target,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-FlowOps-Timestamp": timestamp,
            "X-FlowOps-Nonce": nonce,
            "X-FlowOps-Signature": "sha256=" + _sign_body(secret, timestamp, nonce, body),
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            header = response.headers.get("X-FlowOps-Signature", "")
    except SigningError:
        raise
    except Exception as exc:  # 网络/HTTP 错误统一归一化
        raise SigningError(f"远端签名请求失败: {type(exc).__name__}: {exc}"[:200]) from exc

    expected = _sign_body(secret, timestamp, nonce, raw)
    if not hmac_lib.compare_digest(expected, str(header).removeprefix("sha256=")):
        raise SigningError("远端签名回包校验失败（签名不匹配）")
    try:
        result = json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise SigningError("远端签名回包不是合法 JSON") from exc
    if not isinstance(result, dict) or not str(result.get("sign") or ""):
        raise SigningError("远端签名回包缺少 sign 字段")
    issued_at = result.get("ts")
    if issued_at is not None:
        try:
            skew = abs(int(time.time()) - int(issued_at))
        except (TypeError, ValueError):
            raise SigningError("远端签名回包 ts 非法") from None
        if skew > REMOTE_CLOCK_SKEW_SECONDS:
            raise SigningError(f"远端签名回包已过期（偏差 {skew}s）")
    return {"platform": int(platform), "source": "remote", **result}


def status() -> dict[str, Any]:
    """运维视图：本地签名器清单 + 远端配置是否安全。"""
    url = str(os.environ.get("FLOWOPS_SIGN_URL") or "").strip()
    remote_ok = True
    remote_error = ""
    if url:
        try:
            _check_remote_url(url)
            _remote_secret()
        except SigningError as exc:
            remote_ok = False
            remote_error = str(exc)
    with _LOCK:
        local = {
            str(platform): entry["name"] for platform, entry in _LOCAL_SIGNERS.items()
        }
    return {
        "localSigners": local,
        "remoteConfigured": bool(url),
        "remoteSecure": remote_ok,
        "remoteError": remote_error,
        "clockSkewSeconds": REMOTE_CLOCK_SKEW_SECONDS,
    }
