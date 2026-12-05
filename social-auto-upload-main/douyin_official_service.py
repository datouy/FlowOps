#!/usr/bin/env python3
"""Internal HTTP bridge around the official Douyin CLI.

The production image runs this file on Python 3.13 because ``douyin-cli``
requires that runtime.  The main YunCe process calls this service over the
Compose network.  OAuth secrets and access tokens stay in ``DOUYIN_HOME`` and
are never returned by this HTTP API.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit


MAX_BODY = 64 * 1024
DEFAULT_TIMEOUT = 60
DOUYIN_HOME = Path(os.environ.get("DOUYIN_HOME") or "/data").resolve()
SETTINGS_FILE = DOUYIN_HOME / "config" / "settings.json"
CLI_BIN = os.environ.get("DOUYIN_CLI_BIN") or shutil.which("douyin") or "douyin"
SERVICE_TOKEN = os.environ.get("DOUYIN_CLI_SERVICE_TOKEN", "").strip()
_RUN_LOCK = threading.Lock()
_SCOPE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_PATH_RE = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/-]*$")


class ServiceError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _text(value: Any, name: str, *, required: bool = True, limit: int = 2000) -> str:
    text = str(value or "").strip()
    if required and not text:
        raise ServiceError(f"缺少 {name}")
    if len(text) > limit:
        raise ServiceError(f"{name} 过长")
    if "\n" in text or "\r" in text or "\x00" in text:
        raise ServiceError(f"{name} 包含非法字符")
    return text


def _int(value: Any, name: str, minimum: int, maximum: int, default: int) -> int:
    if value in (None, ""):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ServiceError(f"{name} 必须是整数") from exc
    if parsed < minimum or parsed > maximum:
        raise ServiceError(f"{name} 超出允许范围")
    return parsed


def _json_body(raw: bytes) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ServiceError("请求体必须是 UTF-8 JSON") from exc
    if not isinstance(data, dict):
        raise ServiceError("请求体必须是 JSON 对象")
    return data


def _load_settings() -> dict[str, Any]:
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _openapi_config() -> dict[str, Any]:
    config = _load_settings().get("openapi")
    return config.copy() if isinstance(config, dict) else {}


def _secure_settings() -> None:
    with suppress(OSError):
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        SETTINGS_FILE.parent.chmod(0o700)
        if SETTINGS_FILE.exists():
            SETTINGS_FILE.chmod(0o600)


def _mask(value: Any) -> str:
    text = str(value or "")
    if not text:
        return ""
    if len(text) <= 8:
        return "*" * len(text)
    return f"{text[:4]}…{text[-4:]}"


def _cli_version() -> str:
    try:
        return version("douyin-cli")
    except PackageNotFoundError:
        return "unknown"


def _run_cli(
    arguments: list[str],
    *,
    timeout: int = DEFAULT_TIMEOUT,
    client_secret: str | None = None,
) -> str:
    env = os.environ.copy()
    env["DOUYIN_HOME"] = str(DOUYIN_HOME)
    if client_secret is not None:
        env["DOUYIN_CLIENT_SECRET"] = client_secret
    with _RUN_LOCK:
        try:
            completed = subprocess.run(
                [CLI_BIN, *arguments],
                cwd=str(DOUYIN_HOME),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ServiceError("官方 douyin CLI 未安装", 503) from exc
        except subprocess.TimeoutExpired as exc:
            raise ServiceError("官方 douyin CLI 调用超时", 504) from exc
        _secure_settings()
    if completed.returncode != 0:
        detail = "\n".join(
            part.strip() for part in (completed.stdout, completed.stderr) if part and part.strip()
        )
        detail = detail[-1200:]
        raise ServiceError(f"官方 douyin CLI 调用失败: {detail or completed.returncode}", 502)
    return completed.stdout


def _extract_json(text: str) -> dict[str, Any] | list[Any] | None:
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char not in "[{":
            continue
        try:
            value, _end = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, (dict, list)):
            return value
    return None


def _public_status(*, probe: bool = False, cli_output: str = "") -> dict[str, Any]:
    config = _openapi_config()
    access_token = str(config.get("accessToken") or "")
    open_id = str(config.get("openId") or "")
    result: dict[str, Any] = {
        "available": True,
        "cliVersion": _cli_version(),
        "authorized": bool(access_token and open_id),
        "connected": False,
        "openId": open_id,
        "scopes": [str(item) for item in (config.get("scopes") or []) if item],
        "clientKeyPreview": _mask(config.get("clientKey")),
        "hasClientSecret": bool(config.get("clientSecret")),
        "redirectUri": str(config.get("redirectUri") or ""),
        "expiresIn": int(config.get("expiresIn") or 0),
    }
    if probe:
        payload = _extract_json(cli_output)
        if isinstance(payload, dict):
            result.update({
                "authorized": bool(payload.get("authorized")),
                "connected": bool(payload.get("connected")),
                "openId": str(payload.get("openId") or open_id),
                "scopes": payload.get("scopes") or result["scopes"],
                "userinfo": payload.get("userinfo") or {},
            })
            if payload.get("error"):
                result["error"] = str(payload["error"])[:1000]
    return result


def _status(*, probe: bool = False) -> dict[str, Any]:
    if not probe:
        return _public_status()
    try:
        output = _run_cli(["auth", "status", "--json"], timeout=45)
    except ServiceError as exc:
        if exc.status_code != 502:
            raise
        output = str(exc)
    return _public_status(probe=True, cli_output=output)


def _configure(body: dict[str, Any]) -> dict[str, Any]:
    current = _openapi_config()
    client_key = str(body.get("clientKey") or "").strip() or str(current.get("clientKey") or "")
    if not client_key:
        raise ServiceError("缺少 client_key")
    if len(client_key) > 128:
        raise ServiceError("client_key 过长")
    client_secret = str(body.get("clientSecret") or "").strip() or str(
        current.get("clientSecret") or ""
    )
    if not client_secret:
        raise ServiceError("首次配置必须填写 client_secret")
    redirect_uri = _text(body.get("redirectUri"), "redirect_uri", limit=500)
    if urlsplit(redirect_uri).scheme not in {"http", "https"}:
        raise ServiceError("redirect_uri 必须是 http 或 https 地址")
    scopes_raw = body.get("scopes")
    if isinstance(scopes_raw, str):
        scopes = [item.strip() for item in scopes_raw.split(",") if item.strip()]
    elif isinstance(scopes_raw, list):
        scopes = [str(item).strip() for item in scopes_raw if str(item).strip()]
    else:
        scopes = []
    if not scopes:
        scopes = ["user_info"]
    if len(scopes) > 20 or any(not _SCOPE_RE.fullmatch(item) for item in scopes):
        raise ServiceError("授权 scope 格式不正确")
    arguments = [
        "auth", "login",
        "--client-key", client_key,
        "--redirect-uri", redirect_uri,
        "--no-qr",
    ]
    for scope in scopes:
        arguments.extend(["--scope", scope])
    output = _run_cli(arguments, client_secret=client_secret)
    match = re.search(r"https://open\.douyin\.com/platform/oauth/connect/\?[^\s]+", output)
    if not match:
        raise ServiceError("官方 CLI 未返回授权链接", 502)
    result = _public_status()
    result["authorizationUrl"] = match.group(0)
    return result


def _exchange_code(body: dict[str, Any]) -> dict[str, Any]:
    code = _text(body.get("code"), "code", limit=2048)
    secret = str(_openapi_config().get("clientSecret") or "")
    if not secret:
        raise ServiceError("client_secret 未配置，请先保存应用配置")
    output = _run_cli(["auth", "code", "--code", code], client_secret=secret)
    payload = _extract_json(output)
    result = _public_status()
    if not result["authorized"]:
        detail = ""
        if isinstance(payload, dict):
            data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
            detail = str(data.get("description") or data.get("message") or data.get("error_code") or "")
        raise ServiceError(f"授权码换取 token 失败{(': ' + detail) if detail else ''}", 502)
    return result


def _refresh() -> dict[str, Any]:
    _run_cli(["auth", "refresh"], timeout=45)
    result = _public_status()
    if not result["authorized"]:
        raise ServiceError("刷新后仍未得到官方授权", 502)
    return result


def _logout() -> dict[str, Any]:
    _run_cli(["auth", "logout"])
    return _public_status()


def _comment_list(body: dict[str, Any]) -> Any:
    item_id = _text(body.get("itemId"), "item_id", limit=128)
    cursor = _int(body.get("cursor"), "cursor", 0, 2_147_483_647, 0)
    count = _int(body.get("count"), "count", 1, 50, 20)
    output = _run_cli([
        "api", "comment-list", "--item-id", item_id,
        "--cursor", str(cursor), "--count", str(count),
    ])
    return _extract_json(output) or {"raw": output.strip()}


def _userinfo() -> Any:
    output = _run_cli(["api", "userinfo"], timeout=45)
    return _extract_json(output) or {"raw": output.strip()}


def _comment_reply(body: dict[str, Any]) -> Any:
    item_id = _text(body.get("itemId"), "item_id", limit=128)
    content = _text(body.get("content"), "content", limit=2000)
    comment_id = _text(body.get("commentId"), "comment_id", required=False, limit=128)
    arguments = [
        "api", "comment-reply", "--item-id", item_id,
        "--content", content, "--yes",
    ]
    if comment_id:
        arguments.extend(["--comment-id", comment_id])
    output = _run_cli(arguments, timeout=90)
    return _extract_json(output) or {"raw": output.strip()}


def _im_send(body: dict[str, Any]) -> Any:
    to_user_id = _text(body.get("toUserId"), "to_user_id", limit=256)
    message_type = _text(body.get("messageType") or "text", "message_type", limit=20)
    if message_type not in {"text", "image", "video", "card"}:
        raise ServiceError("不支持的私信类型")
    arguments = [
        "api", "im-message-send", "--to-user-id", to_user_id,
        "--message-type", message_type, "--yes",
    ]
    mappings = (
        ("text", "--text"),
        ("mediaId", "--media-id"),
        ("itemId", "--item-id"),
        ("cardId", "--card-id"),
        ("personaId", "--persona-id"),
        ("clientMessageId", "--client-msg-id"),
    )
    for source, option in mappings:
        value = _text(body.get(source), source, required=False, limit=2000)
        if value:
            arguments.extend([option, value])
    output = _run_cli(arguments, timeout=90)
    return _extract_json(output) or {"raw": output.strip()}


def _pairs(value: Any, name: str) -> dict[str, str]:
    if value in (None, ""):
        return {}
    if not isinstance(value, dict) or len(value) > 50:
        raise ServiceError(f"{name} 必须是对象")
    result: dict[str, str] = {}
    for key, item in value.items():
        clean_key = _text(key, f"{name} key", limit=100)
        result[clean_key] = _text(item, f"{name}.{clean_key}", required=False, limit=2000)
    return result


def _generic_request(body: dict[str, Any]) -> Any:
    method = _text(body.get("method") or "GET", "method", limit=10).upper()
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        raise ServiceError("不支持的 HTTP 方法")
    path = _text(body.get("path"), "path", limit=1000)
    if not _PATH_RE.fullmatch(path) or path.startswith("//"):
        raise ServiceError("官方 API path 必须是以 / 开头的站内路径")
    arguments = ["api", "request", method, path]
    for key, value in _pairs(body.get("params"), "params").items():
        arguments.extend(["--param", f"{key}={value}"])
    forms = _pairs(body.get("form"), "form")
    for key, value in forms.items():
        arguments.extend(["--form", f"{key}={value}"])
    headers = _pairs(body.get("headers"), "headers")
    forbidden = {"access-token", "authorization", "cookie", "host"}
    if any(key.lower() in forbidden for key in headers):
        raise ServiceError("自定义请求头不能覆盖鉴权或 Host")
    for key, value in headers.items():
        arguments.extend(["--header", f"{key}={value}"])
    json_body = body.get("json")
    if json_body not in (None, ""):
        if not isinstance(json_body, (dict, list)):
            raise ServiceError("json 必须是对象或数组")
        encoded = json.dumps(json_body, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 32 * 1024:
            raise ServiceError("JSON 请求体过大")
        arguments.extend(["--json", encoded])
    output = _run_cli(arguments, timeout=90)
    return _extract_json(output) or {"raw": output.strip()}


def _dispatch(method: str, path: str, body: dict[str, Any], query: dict[str, list[str]]) -> Any:
    if method == "GET" and path == "/health":
        return {"available": True, "cliVersion": _cli_version()}
    if method == "GET" and path == "/v1/status":
        probe = str((query.get("probe") or ["0"])[0]).lower() in {"1", "true", "yes"}
        return _status(probe=probe)
    if method != "POST":
        raise ServiceError("method not allowed", 405)
    if path == "/v1/configure":
        return _configure(body)
    if path == "/v1/exchange":
        return _exchange_code(body)
    if path == "/v1/refresh":
        return _refresh()
    if path == "/v1/logout":
        return _logout()
    if path == "/v1/userinfo":
        return _userinfo()
    if path == "/v1/comments/list":
        return _comment_list(body)
    if path == "/v1/comments/reply":
        return _comment_reply(body)
    if path == "/v1/im/send":
        return _im_send(body)
    if path == "/v1/request":
        return _generic_request(body)
    raise ServiceError("not found", 404)


class Handler(BaseHTTPRequestHandler):
    server_version = "FlowOps-DouyinCLI/1"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("%s - %s\n" % (self.log_date_time_string(), fmt % args))

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def _authorized(self) -> bool:
        if not SERVICE_TOKEN:
            return True
        supplied = str(self.headers.get("X-FlowOps-Douyin-Token") or "")
        return hmac.compare_digest(supplied, SERVICE_TOKEN)

    def _handle(self) -> None:
        split = urlsplit(self.path)
        if not (self.command == "GET" and split.path == "/health") and not self._authorized():
            self._json(401, {"ok": False, "error": "unauthorized", "data": None})
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self._json(413, {"ok": False, "error": "request body too large", "data": None})
            return
        try:
            body = _json_body(self.rfile.read(length) if length else b"")
            data = _dispatch(self.command, split.path, body, parse_qs(split.query, keep_blank_values=True))
            self._json(200, {"ok": True, "data": data, "error": None})
        except ServiceError as exc:
            self._json(exc.status_code, {"ok": False, "data": None, "error": str(exc)})
        except Exception as exc:  # pragma: no cover - last-resort boundary
            self._json(500, {"ok": False, "data": None, "error": f"内部错误: {type(exc).__name__}"})

    do_GET = _handle
    do_POST = _handle


def main() -> int:
    host = os.environ.get("DOUYIN_CLI_HOST", "127.0.0.1")
    port = int(os.environ.get("DOUYIN_CLI_PORT", "8790"))
    DOUYIN_HOME.mkdir(parents=True, exist_ok=True)
    _secure_settings()
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"[douyin-cli] listening on http://{host}:{port}, home={DOUYIN_HOME}, cli={CLI_BIN}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
