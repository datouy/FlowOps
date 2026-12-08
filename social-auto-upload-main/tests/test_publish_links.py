# -*- coding: utf-8 -*-
"""作品链接回填：模板映射、显式链接优先、非法 scheme 拦截、落库。"""
from __future__ import annotations

import publish_links


def test_template_per_platform():
    assert (
        publish_links.build_publish_url(3, "7300000000000000000")
        == "https://www.douyin.com/video/7300000000000000000"
    )
    assert (
        publish_links.build_publish_url(1, "abc123")
        == "https://www.xiaohongshu.com/explore/abc123"
    )
    assert (
        publish_links.build_publish_url(4, "3xabc")
        == "https://www.kuaishou.com/short-video/3xabc"
    )
    assert (
        publish_links.build_publish_url(5, "500123")
        == "https://weibo.com/detail/500123"
    )


def test_explicit_platform_url_wins():
    payload = {"post_url": "https://www.xiaohongshu.com/explore/real", "post_id": "x"}
    assert (
        publish_links.build_publish_url(1, "x", payload)
        == "https://www.xiaohongshu.com/explore/real"
    )


def test_nested_payload_url_is_found():
    payload = {"verification": {"detail": {"share_url": "https://example.com/p/1"}}}
    assert publish_links.build_publish_url(3, "", payload) == "https://example.com/p/1"


def test_platform_without_permalink_stays_empty():
    """视频号没有公开作品页：宁可不给链接，也不拼一个 404 地址。"""
    assert publish_links.build_publish_url(2, "123456") == ""
    assert publish_links.supports_link(2) is False


def test_unsafe_scheme_is_rejected():
    # 有作品 id 时回落到平台模板
    assert (
        publish_links.build_publish_url(3, "123", {"post_url": "javascript:alert(1)"})
        == "https://www.douyin.com/video/123"
    )
    # 没有 id 就留空，绝不把 javascript: 交给前端
    assert publish_links.build_publish_url(3, "", {"post_url": "javascript:alert(1)"}) == ""


def test_remote_id_prefers_platform_specific_field():
    assert publish_links.remote_id_from_payload({"post_id": "p1", "id": "local"}) == "p1"
    assert publish_links.remote_id_from_payload({"id": "local"}) == "local"
    assert publish_links.remote_id_from_payload(None) == ""


def test_id_is_url_quoted():
    assert (
        publish_links.build_publish_url(6, "", {"id": "a b"})
        == "https://baijiahao.baidu.com/s?id=a%20b"
    )


def test_record_publish_result_backfills_publish_url(tmp_path, monkeypatch):
    """发布结果落库时把作品链接一起写进 publish_items。"""
    import publish_jobs

    monkeypatch.setattr(publish_jobs, "DB", tmp_path / "publish_jobs.db")
    publish_jobs.init_db()

    with publish_jobs.get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO publish_items (job_id, type, file, cookie, status)"
            " VALUES (?,?,?,?,?)",
            (1, 3, "a.mp4", "c.json", "processing"),
        )
        item_id = int(cursor.lastrowid)
    item = publish_jobs.get_job_item(1, item_id)
    assert item is not None

    publish_jobs._record_publish_result(item, {
        "post_id": "7300000000000000000",
        "state": "success",
        "verified": True,
    })

    updated = publish_jobs.get_job_item(1, item_id)
    assert updated["remote_id"] == "7300000000000000000"
    assert updated["publish_url"] == "https://www.douyin.com/video/7300000000000000000"
