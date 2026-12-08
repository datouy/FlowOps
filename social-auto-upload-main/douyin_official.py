# -*- coding: utf-8 -*-
"""YunCe bridge for the isolated official Douyin CLI service."""
from __future__ import annotations

import os
from typing import Any

import requests
from flask import Blueprint, jsonify, request


bp = Blueprint("douyin_official", __name__)
ROUTE_PREFIX = "/api/v2/douyin/official"


class ServiceUnavailable(RuntimeError):
    pass


class ServiceRejected(RuntimeError):
    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def _base_url() -> str:
    configured = os.environ.get("DOUYIN_CLI_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    return "http://127.0.0.1:8790"


def _service(method: str, path: str, payload: dict[str, Any] | None = None, timeout: float = 60) -> Any:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    service_token = os.environ.get("DOUYIN_CLI_SERVICE_TOKEN", "").strip()
    if service_token:
        headers["X-FlowOps-Douyin-Token"] = service_token
    try:
        response = requests.request(
            method,
            f"{_base_url()}{path}",
            json=payload,
            headers=headers,
            timeout=(3, timeout),
        )
    except requests.RequestException as exc:
        raise ServiceUnavailable(f"无法连接抖音官方 CLI 服务: {exc}") from exc
    try:
        result = response.json()
    except ValueError as exc:
        if response.status_code >= 500:
            raise ServiceUnavailable(
                f"抖音官方 CLI 服务暂不可用（HTTP {response.status_code}）"
            ) from exc
        raise ServiceRejected("抖音官方 CLI 服务返回了非 JSON 响应", 502) from exc
    if not isinstance(result, dict) or not result.get("ok"):
        message = str((result or {}).get("error") or "抖音官方 CLI 调用失败")
        raise ServiceRejected(message, response.status_code if 400 <= response.status_code < 500 else 502)
    return result.get("data")


def _payload() -> dict[str, Any]:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _ok(data: Any, message: str | None = None):
    return jsonify({"code": 200, "msg": message, "data": data}), 200


def _fail(exc: Exception):
    if isinstance(exc, ServiceUnavailable):
        return jsonify({
            "code": 503,
            "msg": str(exc),
            "data": {"available": False},
        }), 503
    status = getattr(exc, "status_code", 502)
    return jsonify({"code": status, "msg": str(exc), "data": None}), status


@bp.get(f"{ROUTE_PREFIX}/status")
def douyin_official_status():
    probe = str(request.args.get("probe") or "").lower() in {"1", "true", "yes"}
    try:
        data = _service("GET", f"/v1/status?probe={'1' if probe else '0'}", timeout=45 if probe else 5)
    except ServiceUnavailable as exc:
        return _ok({
            "available": False,
            "authorized": False,
            "connected": False,
            "message": str(exc),
        })
    except ServiceRejected as exc:
        return _fail(exc)
    return _ok(data)


@bp.post(f"{ROUTE_PREFIX}/configure")
def douyin_official_configure():
    try:
        return _ok(_service("POST", "/v1/configure", _payload(), timeout=45))
    except Exception as exc:
        return _fail(exc)


@bp.post(f"{ROUTE_PREFIX}/exchange")
def douyin_official_exchange():
    try:
        return _ok(_service("POST", "/v1/exchange", _payload(), timeout=60), "官方授权已完成")
    except Exception as exc:
        return _fail(exc)


@bp.post(f"{ROUTE_PREFIX}/refresh")
def douyin_official_refresh():
    try:
        return _ok(_service("POST", "/v1/refresh", {}, timeout=45), "官方 token 已刷新")
    except Exception as exc:
        return _fail(exc)


@bp.post(f"{ROUTE_PREFIX}/logout")
def douyin_official_logout():
    try:
        return _ok(_service("POST", "/v1/logout", {}), "官方授权 token 已清除")
    except Exception as exc:
        return _fail(exc)


@bp.get(f"{ROUTE_PREFIX}/userinfo")
def douyin_official_userinfo():
    try:
        data = _service("POST", "/v1/userinfo", {}, timeout=45)
        return _ok(data)
    except Exception as exc:
        return _fail(exc)


@bp.post(f"{ROUTE_PREFIX}/comments/list")
def douyin_official_comments_list():
    try:
        return _ok(_service("POST", "/v1/comments/list", _payload(), timeout=60))
    except Exception as exc:
        return _fail(exc)


@bp.post(f"{ROUTE_PREFIX}/comments/reply")
def douyin_official_comments_reply():
    try:
        return _ok(_service("POST", "/v1/comments/reply", _payload(), timeout=90), "官方评论回复已提交")
    except Exception as exc:
        return _fail(exc)


@bp.post(f"{ROUTE_PREFIX}/im/send")
def douyin_official_im_send():
    try:
        return _ok(_service("POST", "/v1/im/send", _payload(), timeout=90), "官方私信发送请求已提交")
    except Exception as exc:
        return _fail(exc)


@bp.post(f"{ROUTE_PREFIX}/request")
def douyin_official_request():
    try:
        return _ok(_service("POST", "/v1/request", _payload(), timeout=90))
    except Exception as exc:
        return _fail(exc)


def register(app) -> None:
    app.register_blueprint(bp)
