# -*- coding: utf-8 -*-
"""Web 端自身登录会话：滑动续期 + 刷新令牌旋转 + 复用检测。

用最小 Flask app 挂 ``user_auth.bp``，库里只有一个管理员账号，全程只读本进程
的临时 SQLite，不碰真实 ``db/database.db``。
"""
from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest
from flask import Flask

import runtime_config
import user_auth


PASSWORD = "yunce-test-pass-1"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db = tmp_path / "db" / "database.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(user_auth, "DB", db)
    monkeypatch.setattr(runtime_config, "PERSONAL_AUTH", True)
    user_auth._INITIALIZED.clear()
    user_auth.init_auth_schema()
    user_auth.create_user("alice", PASSWORD, runtime_config.ROLE_ADMIN, [], must_change_password=False)

    app = Flask(__name__)
    app.register_blueprint(user_auth.bp)
    app.config.update(TESTING=True)
    with app.test_client() as test_client:
        yield test_client, db


def _login(client):
    response = client.post("/api/v2/auth/login", json={"username": "alice", "password": PASSWORD})
    assert response.status_code == 200, response.get_json()
    return response.get_json()["data"]


def _live_sessions(db: Path) -> int:
    with sqlite3.connect(str(db)) as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM sessions WHERE revoked_at IS NULL"
        ).fetchone()[0]


def test_login_issues_refresh_token_and_cookie(client):
    http, _db = client
    payload = _login(http)
    assert payload["token"]
    assert payload["refreshToken"]
    assert payload["refreshExpiresAt"]
    # 同源部署时刷新令牌走 HttpOnly Cookie
    set_cookie = http.post(
        "/api/v2/auth/login", json={"username": "alice", "password": PASSWORD}
    ).headers.get("Set-Cookie", "")
    assert user_auth.REFRESH_COOKIE_NAME in set_cookie
    assert "HttpOnly" in set_cookie


def test_refresh_rotates_both_tokens_and_keeps_one_live_session(client):
    http, db = client
    first = _login(http)
    response = http.post("/api/v2/auth/refresh", json={"refreshToken": first["refreshToken"]})
    assert response.status_code == 200, response.get_json()
    second = response.get_json()["data"]
    assert second["token"] and second["token"] != first["token"]
    assert second["refreshToken"] and second["refreshToken"] != first["refreshToken"]
    assert _live_sessions(db) == 1


def test_reusing_rotated_refresh_token_revokes_everything(client):
    http, db = client
    first = _login(http)
    http.post("/api/v2/auth/refresh", json={"refreshToken": first["refreshToken"]})

    # 换一个不带 Cookie 的客户端，确保用的是"旧的"刷新令牌（模拟泄漏后被重放）
    with http.application.test_client() as fresh:
        replay = fresh.post(
            "/api/v2/auth/refresh", json={"refreshToken": first["refreshToken"]}
        )
    assert replay.status_code == 401
    # 复用 = 可能泄漏：该用户的全部会话与刷新令牌一起作废
    assert _live_sessions(db) == 0
    with sqlite3.connect(str(db)) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM session_refresh_tokens WHERE revoked_at IS NULL"
        ).fetchone()[0] == 0


def test_refresh_rejects_garbage_and_missing_token(client):
    http, _db = client
    assert http.post("/api/v2/auth/refresh", json={}).status_code == 401
    assert http.post("/api/v2/auth/refresh", json={"refreshToken": "nope"}).status_code == 401


def test_sliding_extends_session_when_half_window_left(client):
    http, db = client
    payload = _login(http)
    token_hash = user_auth.hash_session_token(payload["token"])
    soon = (user_auth._now() + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(str(db)) as conn:
        conn.execute("UPDATE sessions SET expires_at=? WHERE id=?", (soon, token_hash))
        conn.commit()

    identity = user_auth.authenticate_session(payload["token"])
    assert identity is not None and identity.get("source") == "session"
    with sqlite3.connect(str(db)) as conn:
        expires = conn.execute(
            "SELECT expires_at FROM sessions WHERE id=?", (token_hash,)
        ).fetchone()[0]
    remaining = user_auth._parse_stamp(expires) - user_auth._now()
    assert remaining > timedelta(hours=6)  # 被续回完整窗口（12h），远超原来的 1h


def test_sliding_respects_absolute_cap(client, monkeypatch):
    http, db = client
    payload = _login(http)
    token_hash = user_auth.hash_session_token(payload["token"])
    monkeypatch.setattr(user_auth, "SESSION_ABSOLUTE_DAYS", 1)
    created = (user_auth._now() - timedelta(hours=23, minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
    soon = (user_auth._now() + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(str(db)) as conn:
        conn.execute(
            "UPDATE sessions SET created_at=?, expires_at=? WHERE id=?", (created, soon, token_hash)
        )
        conn.commit()

    assert user_auth.authenticate_session(payload["token"]) is not None
    with sqlite3.connect(str(db)) as conn:
        expires = conn.execute(
            "SELECT expires_at FROM sessions WHERE id=?", (token_hash,)
        ).fetchone()[0]
    # 绝对上限 = created + 1 天，只剩约 30 分钟，不能被滑成 12 小时
    assert user_auth._parse_stamp(expires) <= user_auth._now() + timedelta(hours=1)


def test_logout_kills_refresh_token(client):
    http, db = client
    payload = _login(http)
    http.post(
        "/api/v2/auth/logout",
        headers={"X-YunCe-Token": payload["token"]},
    )
    assert _live_sessions(db) == 0
    assert http.post(
        "/api/v2/auth/refresh", json={"refreshToken": payload["refreshToken"]}
    ).status_code == 401


def test_password_change_invalidates_refresh_tokens(client):
    http, db = client
    payload = _login(http)
    user_auth.change_own_password("alice", PASSWORD, "another-strong-pass-2")
    with sqlite3.connect(str(db)) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM session_refresh_tokens WHERE revoked_at IS NULL"
        ).fetchone()[0] == 0
    assert http.post(
        "/api/v2/auth/refresh", json={"refreshToken": payload["refreshToken"]}
    ).status_code == 401
