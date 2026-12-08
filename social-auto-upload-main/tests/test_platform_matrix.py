# -*- coding: utf-8 -*-
"""平台矩阵一致性：元数据 / 发布入口 / 登录目标 / 保活探针 / 链接模板 对齐。

这类"分散在多处的平台清单"最容易出现的问题就是加了一个平台、漏了某一处，
上线后表现为"前端能选、发布报 unsupported"或"登录窗口打不开"。这些断言
就是防止那种回归。
"""
from __future__ import annotations

import session_ledger
import session_probe
from interactive_login import PLATFORM_LOGIN_TARGETS
from myUtils.platform_registry import (
    PLATFORM_META,
    PLATFORM_NAMES,
    PUBLISHERS,
    get_platform_meta,
    get_publisher,
)

EXPECTED_NAMES = {
    1: "小红书",
    2: "视频号",
    3: "抖音",
    4: "快手",
    5: "微博",
    6: "百家号",
    7: "虎扑",
    8: "YouTube",
    9: "TikTok",
    10: "支付宝生活号",
}


def test_matrix_covers_ten_platforms():
    assert set(PLATFORM_META) == set(EXPECTED_NAMES)
    assert PLATFORM_NAMES == EXPECTED_NAMES


def test_every_platform_has_a_publisher():
    assert set(PUBLISHERS) == set(PLATFORM_META)
    for platform in PLATFORM_META:
        assert callable(get_publisher(platform))


def test_every_platform_has_an_interactive_login_target():
    """登录窗口要覆盖全部可发布平台，不能只覆盖前三个。"""
    types = {int(meta["type"]) for meta in PLATFORM_LOGIN_TARGETS.values()}
    assert types == set(PLATFORM_META), f"登录目标缺平台: {set(PLATFORM_META) - types}"
    for key, meta in PLATFORM_LOGIN_TARGETS.items():
        assert str(meta.get("label") or ""), f"{key} 缺少中文标签"
        assert str(meta.get("url") or "").startswith("https://"), f"{key} 登录地址必须是 https"


def test_every_platform_has_session_cookie_names():
    for platform in PLATFORM_META:
        assert session_ledger.PLATFORM_SESSION_COOKIES.get(platform), f"{platform} 缺少会话 cookie 名单"
        assert session_ledger.session_cookie_names(platform)
        assert session_ledger.device_cookie_names(platform)


def test_every_platform_can_be_touched_by_keeper():
    """抖音用专门的首页序列，其余平台必须有 PLATFORM_TOUCH_TARGETS 配置。"""
    for platform in PLATFORM_META:
        if platform == 3:
            assert session_probe.DOUYIN_URLS
            continue
        target = session_probe.target_for(platform)
        assert target and target["urls"], f"{platform} 缺少触达页面配置"
        for url in target["urls"]:
            assert url.startswith("https://"), f"{platform} 触达地址必须是 https"


def test_capability_flags_match_verified_reality():
    """只有抖音/小红书/视频号实现了发布后回查，其余必须是"已提交未验证"。"""
    verified = {platform for platform in PLATFORM_META if get_platform_meta(platform)["verification_supported"]}
    assert verified == {1, 2, 3}
    for platform in set(PLATFORM_META) - verified:
        assert get_platform_meta(platform)["supports_remote_manage"] is False


def test_title_limits_are_positive_and_sane():
    for platform, meta in PLATFORM_META.items():
        assert 10 <= meta["title_max"] <= 120, f"{platform} 标题上限异常"
        assert 1 <= meta["tags_max"] <= 30
        assert 100 <= meta["desc_max"] <= 5000


def test_new_platforms_route_through_simple_publisher(monkeypatch):
    """7~10 都走同一个简化发布入口，参数映射不能错位。"""
    import myUtils.postVideo as post_video
    import publish_jobs

    calls = {}

    def fake_simple(platform, title, files, tags, account_file, desc="", thumbnail_path=""):
        calls.update({
            "platform": platform, "title": title, "files": files,
            "tags": tags, "account_file": account_file, "desc": desc,
        })
        return [{"verified": False, "state": "submitted"}]

    monkeypatch.setattr(post_video, "post_video_simple", fake_simple)
    # 封面解析会去磁盘找文件；这里只验参数透传
    monkeypatch.setattr(publish_jobs, "_ensure_thumbnail", lambda files, extra: "")

    for platform in (7, 8, 9, 10):
        result = PUBLISHERS[platform](
            title="标题", files=["a.mp4"], tags=["t"], account_list=["c.enc"],
            desc="正文", thumbnail="cover.jpg",
        )
        assert result[0]["state"] == "submitted"
        assert calls["platform"] == platform
        assert calls["account_file"] == ["c.enc"]
        assert calls["desc"] == "正文"


def test_simple_uploader_builder_rejects_unknown_platform():
    import pytest

    from myUtils.postVideo import _build_simple_uploader

    with pytest.raises(ValueError):
        _build_simple_uploader(99, "t", "f.mp4", [], "c.enc", "", "")
