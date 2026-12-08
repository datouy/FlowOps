# -*- coding: utf-8 -*-
"""发布自检：结论口径、落库、能力联动。

"登录正常"不等于"能发布"——这组用例锁住的就是这条区别。
"""
from __future__ import annotations

import time

import account_capabilities
import publish_eligibility


def _classify(**kwargs):
    return publish_eligibility.classify(**kwargs)


# --------------------------------------------------------------- 判定口径

def test_network_error_is_not_ineligible():
    result = _classify(error_kind="TimeoutError: timeout")
    assert result["outcome"] == "network"
    assert result["canPublish"] is False


def test_login_url_is_login_required():
    result = _classify(url="https://passport.hupu.com/login?x=1", login_hints=("passport.hupu.com",))
    assert result["outcome"] == "login_required"


def test_login_text_without_upload_is_login_required():
    result = _classify(url="https://weibo.com/upload", body="请先登录后查看", upload_inputs=0)
    assert result["outcome"] == "login_required"


def test_risk_marker_is_risk_not_ineligible():
    result = _classify(url="https://cp.kuaishou.com/x", body="请完成安全验证")
    assert result["outcome"] == "risk"
    assert result["canPublish"] is False


def test_permission_marker_is_ineligible_with_reason():
    result = _classify(
        url="https://creator.douyin.com/creator-micro/content/upload",
        body="发布前请先完成实名认证",
        blocked_markers=("实名认证",),
    )
    assert result["outcome"] == "ineligible"
    assert "实名认证" in result["reason"]


def test_upload_input_means_ready():
    result = _classify(url="https://cp.kuaishou.com/article/publish/video", upload_inputs=2)
    assert result["outcome"] == "ready"
    assert result["canPublish"] is True


def test_ready_selector_means_ready():
    result = _classify(url="https://studio.youtube.com", ready_selector="#upload-picker")
    assert result["outcome"] == "ready"


def test_nothing_recognised_is_unknown():
    result = _classify(url="https://c.alipay.com/page/content-creation/posts", body="加载中")
    assert result["outcome"] == "unknown"
    assert result["canPublish"] is False


def test_every_platform_has_a_publish_probe():
    from myUtils.platform_registry import PLATFORM_META

    assert set(publish_eligibility.supported_platforms()) == set(PLATFORM_META)
    for platform, target in publish_eligibility.PLATFORM_PUBLISH_PROBES.items():
        assert target["url"].startswith("https://"), f"{platform} 发布页必须是 https"


# --------------------------------------------------------------- 落库

def _base(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    publish_eligibility.reset_for_tests()
    return base


def test_record_and_state_roundtrip(tmp_path):
    base = _base(tmp_path)
    publish_eligibility.record(
        7, 7, "ineligible", can_publish=False,
        reason="平台提示「实名认证」", evidence="url=https://x", base_dir=base,
    )
    state = publish_eligibility.state_for(7, base_dir=base)
    assert state["outcome"] == "ineligible"
    assert state["blocked"] is True
    assert "实名认证" in state["reason"]
    assert state["checkedAt"]


def test_latest_by_account_keeps_newest_only(tmp_path):
    base = _base(tmp_path)
    publish_eligibility.record(8, 8, "unknown", reason="第一次", base_dir=base)
    time.sleep(0.01)
    publish_eligibility.record(8, 8, "ready", can_publish=True, reason="第二次", base_dir=base)
    publish_eligibility.record(9, 9, "login_required", reason="掉登录", base_dir=base)

    latest = publish_eligibility.latest_by_account(base_dir=base)
    assert latest["8"]["outcome"] == "ready"
    assert latest["9"]["blocked"] is True
    assert "9" in latest and "8" in latest


def test_unknown_outcome_is_normalised(tmp_path):
    base = _base(tmp_path)
    publish_eligibility.record(10, 10, "!!!", base_dir=base)
    assert publish_eligibility.state_for(10, base_dir=base)["outcome"] == "unknown"


# --------------------------------------------------------------- 能力联动

def _account(platform_type: int = 7) -> dict:
    return {
        "platform": {"type": platform_type, "label": "虎扑"},
        "cookie": {"exists": True, "name": "a.enc"},
        "status": 1,
        "failReason": "",
        "identity": {"bound": True, "masked": "abc123…"},
        "automation": {"paused": False},
    }


def test_publish_capability_uses_real_check_when_present():
    account = _account()
    blocked = account_capabilities.build_account_capabilities(
        account, None, {"outcome": "ineligible", "reason": "需要实名认证"},
    )["publish"]
    assert blocked["state"] == "blocked"
    assert "实名认证" in blocked["reason"]

    ready = account_capabilities.build_account_capabilities(
        account, None, {"outcome": "ready", "checkedAt": "2026-11-30 10:00:00"},
    )["publish"]
    assert ready["state"] == "ready"
    assert "发布自检" in ready["reason"]


def test_publish_capability_without_check_is_static_and_labelled():
    capability = account_capabilities.build_account_capabilities(_account(), None, {})["publish"]
    assert capability["state"] == "ready"
    assert "未做发布自检" in capability["reason"]


def test_network_failure_does_not_block_publish():
    capability = account_capabilities.build_account_capabilities(
        _account(), None, {"outcome": "network", "reason": "超时"},
    )["publish"]
    assert capability["state"] == "unknown"
    assert capability["ok"] is False


def test_unsupported_platform_still_reports_unsupported():
    account = _account(platform_type=99)
    capability = account_capabilities.build_account_capabilities(
        account, None, {"outcome": "ready"},
    )["publish"]
    assert capability["state"] == "unsupported"
