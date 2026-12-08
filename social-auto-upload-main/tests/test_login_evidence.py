# -*- coding: utf-8 -*-
"""登录判定：接口级证据 + 失败诊断。

对齐蚁小二"hook 平台 auth_data 判登录"的做法：cookie 名单猜错时靠接口证据兜底，
判定失败时把"见过哪些 cookie 名、有没有命中接口特征"直接报出来。
"""
from __future__ import annotations

from interactive_login import (
    PLATFORM_AUTH_URL_PATTERNS,
    PLATFORM_LOGIN_TARGETS,
    InteractivePlatformLogin,
)


def _session(platform: str) -> InteractivePlatformLogin:
    return InteractivePlatformLogin("sid-test", "测试号", None, platform=platform)


class _Context:
    def __init__(self, names: list[str]) -> None:
        self._cookies = [
            {"name": name, "value": "v", "domain": ".example.com"} for name in names
        ]

    def cookies(self):
        return self._cookies


class _Page:
    def __init__(self, url: str) -> None:
        self.url = url


def test_every_login_platform_has_auth_evidence_patterns():
    for key in PLATFORM_LOGIN_TARGETS:
        assert PLATFORM_AUTH_URL_PATTERNS.get(key), f"{key} 缺少登录接口特征"


def test_cookie_hit_after_leaving_login_page_is_success():
    session = _session("weibo")
    session._auth_evidence = []
    assert session._is_logged_in(_Context(["SUB"]), _Page("https://weibo.com/")) is True


def test_cookie_hit_but_still_on_login_page_is_not_success():
    session = _session("weibo")
    session._auth_evidence = []
    assert session._is_logged_in(_Context(["SUB"]), _Page("https://weibo.com/login.php")) is False


def test_auth_api_evidence_overrides_login_page():
    """抓到了平台登录接口，就说明会话是真的——URL 停在中间页也认。"""
    session = _session("weibo")
    session._auth_evidence = ["https://weibo.com/ajax/profile/info"]
    assert session._is_logged_in(_Context(["SUB"]), _Page("https://weibo.com/login.php")) is True


def test_evidence_alone_is_not_enough_when_cookie_names_are_missing():
    """只命中接口不算登录成功。

    实测踩过：快手登录页也会调创作者接口，若据此判成功就会存下一份没有会话票
    的废凭据（后续发布全失败）。接口证据只用于诊断与"已离开登录页"的加权。
    """
    session = _session("tiktok")
    session._auth_evidence = ["https://www.tiktok.com/api/user/detail/"]
    assert session._is_logged_in(_Context(["unexpected_cookie"]), _Page("https://www.tiktok.com/")) is False


def test_no_cookie_no_evidence_is_failure():
    session = _session("hupu")
    session._auth_evidence = []
    assert session._is_logged_in(_Context([]), _Page("https://passport.hupu.com/v2/login")) is False


def test_observed_cookie_names_are_recorded_for_diagnosis():
    session = _session("kuaishou")
    session._auth_evidence = []
    session._is_logged_in(_Context(["kuaishou.web.cp.api_ph", "did"]), _Page("https://cp.kuaishou.com/"))
    assert "kuaishou.web.cp.api_ph" in session._observed_cookies


def test_diagnosis_names_the_missing_session_cookies():
    session = _session("hupu")
    session._auth_evidence = []
    session._observe_cookies({"huputiyu", "did"})
    message = session._diagnose("官方登录窗口已超时")
    assert "未捕捉到登录接口" in message
    assert "huputiyu" in message or "_HUPUSSOID" in message
    assert "bbs.hupu.com/api/" in message


def test_snapshot_exposes_evidence_but_not_cookie_values():
    session = _session("alipay")
    session._auth_evidence = ["https://c.alipay.com/api/x"]
    session._observe_cookies({"cna", "zone"})
    snapshot = session.snapshot()
    assert snapshot["authEvidence"] == ["https://c.alipay.com/api/x"]
    assert "cna" in snapshot["observedCookies"]
    # 只暴露名字，不暴露值
    assert all("value" not in str(item) for item in snapshot["observedCookies"])
