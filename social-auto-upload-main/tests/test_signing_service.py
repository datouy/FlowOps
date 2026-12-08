# -*- coding: utf-8 -*-
"""签名服务：本地优先、远端强制 https + 回包 HMAC 校验。

对应"不把签名外包给明文 HTTP 服务"这条：本地签名器必须能用；远端只在
配置后启用，且任何一项安全校验不过都必须拒用（而不是凑合用）。
"""
from __future__ import annotations

import hashlib
import hmac as hmac_lib
import json
import time

import pytest

import signing_service


def _hmac(secret: str, timestamp: str, nonce: str, body: bytes) -> str:
    message = f"{timestamp}.{nonce}.".encode() + body
    return hmac_lib.new(secret.encode(), message, hashlib.sha256).hexdigest()


class _FakeResponse:
    def __init__(self, body: bytes, headers: dict[str, str]) -> None:
        self._body = body
        self.headers = headers

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _header(request, name: str) -> str:
    """urllib 会把头名规范化成 ``X-Flowops-Timestamp`` 这种形式，这里忽略大小写。"""
    wanted = name.lower()
    for key, value in request.headers.items():
        if key.lower() == wanted:
            return str(value)
    return ""


def test_local_signer_is_used_without_any_network(monkeypatch):
    monkeypatch.delenv("FLOWOPS_SIGN_URL", raising=False)
    calls = []

    def signer(payload):
        calls.append(payload)
        return {"sign": "local-sign"}

    signing_service.register_local_signer(1, signer, name="xhs-local")
    try:
        result = signing_service.sign(1, {"url": "/api/x"})
        assert result["source"] == "local"
        assert result["sign"] == "local-sign"
        assert result["signer"] == "xhs-local"
        assert calls == [{"url": "/api/x"}]
        assert signing_service.has_local_signer(1)
        assert signing_service.status()["localSigners"]["1"] == "xhs-local"
    finally:
        signing_service.unregister_local_signer(1)


def test_missing_signer_reports_actionable_error(monkeypatch):
    monkeypatch.delenv("FLOWOPS_SIGN_URL", raising=False)
    signing_service.unregister_local_signer(2)
    with pytest.raises(signing_service.SigningError) as exc:
        signing_service.sign(2, {})
    assert "FLOWOPS_SIGN_URL" in str(exc.value)


def test_http_remote_signer_is_rejected(monkeypatch):
    monkeypatch.setenv("FLOWOPS_SIGN_URL", "http://qianming.example.com:5008/Sign/GetSign")
    monkeypatch.setenv("FLOWOPS_SIGN_KEY", "k")
    with pytest.raises(signing_service.SigningError) as exc:
        signing_service.sign(3, {})
    assert "https" in str(exc.value)


def test_loopback_http_remote_signer_is_allowed(monkeypatch):
    """本地调试允许 http://127.0.0.1。"""
    secret = "k"
    monkeypatch.setenv("FLOWOPS_SIGN_URL", "http://127.0.0.1:9000/sign")
    monkeypatch.setenv("FLOWOPS_SIGN_KEY", secret)
    captured = {}

    def fake_urlopen(request, timeout=None):
        timestamp = _header(request, "X-FlowOps-Timestamp")
        nonce = _header(request, "X-FlowOps-Nonce")
        body = json.dumps({"sign": "remote-sign", "ts": int(time.time())}).encode()
        signature = _hmac(secret, timestamp, nonce, body)
        captured["url"] = request.full_url
        return _FakeResponse(body, {"X-FlowOps-Signature": "sha256=" + signature})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    result = signing_service.sign(3, {"url": "/aweme"})
    assert result["source"] == "remote"
    assert result["sign"] == "remote-sign"
    assert captured["url"].startswith("http://127.0.0.1:9000/")


def test_remote_response_with_bad_signature_is_rejected(monkeypatch):
    monkeypatch.setenv("FLOWOPS_SIGN_URL", "https://sign.example.com/sign")
    monkeypatch.setenv("FLOWOPS_SIGN_KEY", "k")

    def fake_urlopen(request, timeout=None):
        body = json.dumps({"sign": "remote-sign", "ts": int(time.time())}).encode()
        return _FakeResponse(body, {"X-FlowOps-Signature": "sha256=deadbeef"})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(signing_service.SigningError) as exc:
        signing_service.sign(3, {})
    assert "回包校验失败" in str(exc.value)


def test_remote_response_with_stale_timestamp_is_rejected(monkeypatch):
    secret = "k"
    monkeypatch.setenv("FLOWOPS_SIGN_URL", "https://sign.example.com/sign")
    monkeypatch.setenv("FLOWOPS_SIGN_KEY", secret)
    stale = int(time.time()) - 7200

    def fake_urlopen(request, timeout=None):
        timestamp = _header(request, "X-FlowOps-Timestamp")
        nonce = _header(request, "X-FlowOps-Nonce")
        body = json.dumps({"sign": "remote-sign", "ts": stale}).encode()
        return _FakeResponse(body, {
            "X-FlowOps-Signature": "sha256=" + _hmac(secret, timestamp, nonce, body),
        })

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    with pytest.raises(signing_service.SigningError) as exc:
        signing_service.sign(3, {})
    assert "过期" in str(exc.value)


def test_status_flags_insecure_remote_configuration(monkeypatch):
    monkeypatch.setenv("FLOWOPS_SIGN_URL", "http://sign.example.com/sign")
    monkeypatch.delenv("FLOWOPS_SIGN_KEY", raising=False)
    status = signing_service.status()
    assert status["remoteConfigured"] is True
    assert status["remoteSecure"] is False
    assert status["remoteError"]
