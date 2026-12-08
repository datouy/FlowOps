# -*- coding: utf-8 -*-
"""保活探针的平台化：窗口口径 / 探针选择 / 页面判定。

对应蚁小二的"每平台一个适配器"：不同平台的会话 cookie、设备票、登录墙
文案都不一样，这里用假 context 把判定链路钉死，不依赖真实浏览器。
"""
from __future__ import annotations

import asyncio
import time

import session_keeper
import session_ledger
import session_probe


def _cookie(name: str, value: str = "v1", days: float = 30) -> dict:
    return {
        "name": name,
        "value": value,
        "domain": ".example.com",
        "expires": time.time() + days * 86400,
    }


# --------------------------------------------------------------- 窗口口径

def test_window_falls_back_to_platform_session_cookie():
    """小红书没有 sid_guard：用 web_session 的到期时间算出窗口。"""
    window = session_probe.window_from_cookies([_cookie("web_session")], 1)
    assert window["source"] == "cookie_expiry"
    assert window["expiresAt"]


def test_window_prefers_sid_guard_over_cookie_expiry():
    cookies = [
        _cookie("sid_tt"),
        {
            "name": "sid_guard",
            "value": "abc%7C1795158142%7C5184000%7CTue",
            "domain": ".douyin.com",
            "expires": time.time() + 3600,
        },
    ]
    window = session_probe.window_from_cookies(cookies, 3)
    assert window["source"] == "sid_guard"
    assert window["validDays"] == 60.0


def test_window_is_empty_without_session_cookie():
    window = session_probe.window_from_cookies([_cookie("ttwid")], 3)
    assert window["expiresAt"] == ""
    assert window["source"] == ""


def test_platform_cookie_names_are_split_by_platform():
    """视频号把 wxuin 当会话票，就不能再当设备票重复计数。"""
    assert "wxuin" in session_ledger.session_cookie_names(2)
    assert "wxuin" not in session_ledger.device_cookie_names(2)
    assert "wxuin" in session_ledger.device_cookie_names(3)
    assert "a1" in session_ledger.device_cookie_names(1)


def test_every_publishing_platform_has_a_touch_target():
    for platform in (1, 2, 4, 5, 6):
        target = session_probe.target_for(platform)
        assert target and target["urls"], f"平台 {platform} 缺少触达配置"
    assert set(session_probe.supported_platforms()) >= {1, 2, 3, 4, 5, 6}


# --------------------------------------------------------------- 探针选择

def test_platform_runner_routes_by_platform(monkeypatch):
    monkeypatch.delenv("FLOWOPS_KEEPER_PLATFORM_TOUCH", raising=False)
    assert session_keeper.platform_runner(3) is session_keeper._touch_douyin
    assert session_keeper.platform_runner(1) is session_keeper._touch_generic
    # 没有触达配置的平台退回纯存活校验
    assert session_keeper.platform_runner(99) is session_keeper._touch_other


def test_platform_touch_can_be_disabled(monkeypatch):
    monkeypatch.setenv("FLOWOPS_KEEPER_PLATFORM_TOUCH", "0")
    assert session_keeper.platform_runner(1) is session_keeper._touch_other


def test_touch_account_accepts_two_argument_probe(tmp_path, monkeypatch):
    """归一化后的探针签名是 (cookie_path, account)。"""
    from functools import partial

    base = tmp_path / "base"
    base.mkdir()
    monkeypatch.setattr(
        session_ledger, "record", partial(session_ledger.record, base_dir=base),
    )
    monkeypatch.setattr(session_keeper, "_cookie_path", lambda item: tmp_path / "a.enc")
    monkeypatch.setattr(session_keeper, "_apply_health", lambda item, payload: None)
    monkeypatch.setattr(session_keeper, "_maybe_warn", lambda item, payload: None)

    seen = {}

    async def probe(cookie_path, account):
        seen["path"] = cookie_path
        seen["account"] = account["id"]
        return {"outcome": "device_refreshed", "window": {"expiresAt": "2030-01-01 00:00:00"}}

    account = {"id": 51, "type": 1, "userName": "小红书号", "filePath": "a.enc"}
    result = asyncio.run(session_keeper.touch_account(account, probe=probe))
    assert result["outcome"] == "device_refreshed"
    assert seen == {"path": tmp_path / "a.enc", "account": 51}


# --------------------------------------------------------------- 页面判定

class _Locator:
    def __init__(self, text: str) -> None:
        self._text = text

    async def inner_text(self, timeout: float | None = None) -> str:
        return self._text


class _Response:
    status = 200


class _Page:
    def __init__(self, body: str, error: Exception | None = None) -> None:
        self._body = body
        self._error = error
        self.url = ""
        self.visited: list[str] = []

    async def goto(self, url: str, wait_until: str | None = None, timeout: int | None = None):
        if self._error is not None:
            raise self._error
        self.url = url
        self.visited.append(url)
        return _Response()

    async def wait_for_timeout(self, milliseconds: int) -> None:
        return None

    def locator(self, selector: str) -> _Locator:
        return _Locator(self._body)

    async def close(self) -> None:
        return None


class _Context:
    """最小 context：两次 cookies() 分别返回"触达前/触达后"。"""

    def __init__(self, page: _Page, before: list[dict], after: list[dict]) -> None:
        self._page = page
        self._before = before
        self._after = after
        self._reads = 0
        self.listeners: list[tuple[str, object]] = []

    async def new_page(self) -> _Page:
        return self._page

    async def cookies(self) -> list[dict]:
        self._reads += 1
        return self._before if self._reads == 1 else self._after

    def on(self, event: str, handler) -> None:
        self.listeners.append((event, handler))


def _run(platform: int, body: str, before: list[dict], after: list[dict], error=None):
    context = _Context(_Page(body, error), before, after)
    return asyncio.run(
        session_probe.touch_platform(context, platform, stop_seconds=0.01)
    )


def test_login_wall_marks_account_expired():
    result = _run(1, "扫码登录 登录创作服务平台", [_cookie("web_session")], [_cookie("web_session")])
    assert result["outcome"] == "expired"
    assert result["alive"] is False


def test_risk_wall_is_not_treated_as_logout():
    result = _run(2, "请完成安全验证后继续", [_cookie("sessionid")], [_cookie("sessionid")])
    assert result["outcome"] == "risk"
    assert result["alive"] is True


def test_generic_cookie_rotation_counts_as_device_refresh():
    """没命中已知设备票名单时，任何非会话 cookie 变化都算"这次访问被当真"。"""
    before = [_cookie("web_session"), _cookie("zzz_trace", "old")]
    after = [_cookie("web_session"), _cookie("zzz_trace", "new")]
    result = _run(1, "创作服务平台", before, after)
    assert result["outcome"] == "device_refreshed"
    assert result["deviceChanges"][0]["scope"] == "fallback"


def test_session_rotation_is_reported_as_renewed():
    before = [_cookie("web_session", "old")]
    after = [_cookie("web_session", "new")]
    result = _run(1, "创作服务平台", before, after)
    assert result["outcome"] == "renewed"
    assert result["sessionChanges"][0]["change"] == "rotated"


def test_timeout_is_network_not_expired():
    result = _run(
        4, "", [], [], error=TimeoutError("Timeout 45000ms exceeded"),
    )
    assert result["outcome"] == "network"
    assert result["alive"] is True


def test_navigation_uses_platform_configured_pages():
    result = _run(5, "微博首页", [_cookie("SUB")], [_cookie("SUB")])
    assert [item["url"] for item in result["navigation"]] == list(
        session_probe.PLATFORM_TOUCH_TARGETS[5]["urls"]
    )
