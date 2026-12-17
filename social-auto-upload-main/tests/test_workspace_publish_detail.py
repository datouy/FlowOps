from __future__ import annotations

import p0_workspace


def test_publish_failure_detail_uses_chinese_counts_and_reason():
    detail = p0_workspace._friendly_publish_detail(
        '{"success": 0, "failed": 1, "skipped": 0}',
        "上传前检查失败: cookie文件不存在，请重新登录: E:\\private\\cookiesFile\\abc.json",
    )

    assert detail == "失败 1 项；登录凭据不存在或已失效，请重新登录"
    assert "E:\\private" not in detail


def test_skipped_publish_detail_does_not_expose_local_paths():
    detail = p0_workspace._friendly_publish_detail(
        {"success": 0, "failed": 0, "skipped": 1},
        "上传前检查失败: profile 文件缺失 E:\\private\\profiles\\demo",
    )

    assert detail.startswith("跳过 1 项；")
    assert "E:\\private" not in detail
    assert "本机文件" in detail


def test_unix_path_and_english_cookie_error_are_made_safe_and_readable():
    assert p0_workspace._friendly_error_text(
        "profile missing /opt/flowOps/profiles/demo"
    ) == "profile missing 本机文件"
    assert p0_workspace._friendly_error_text(
        "cookie missing: /opt/flowOps/cookiesFile/abc.json"
    ) == "登录凭据不存在或已失效，请重新登录"


def test_pending_review_detail_has_next_step():
    assert p0_workspace._friendly_job_detail("pending_review", "{}") == "内容待审核，通过后可继续排期发布"
