from __future__ import annotations

import pytest

from myUtils import platform_registry
from myUtils import postVideo


def test_unimplemented_article_platforms_are_not_advertised():
    assert platform_registry.article_platforms() == []

    for platform_type in (1, 5, 6):
        assert platform_registry.supports_article(platform_type) is False


@pytest.mark.parametrize(
    ("publisher", "kwargs"),
    [
        (postVideo.post_article_xhs, {
            "title": "标题", "tags": [], "account_file": [], "desc": "正文",
        }),
        (postVideo.post_article_weibo, {
            "title": "标题", "tags": [], "account_file": [], "desc": "正文",
        }),
        (postVideo.post_article_baijiahao, {
            "title": "标题", "tags": [], "account_file": [], "desc": "正文",
        }),
    ],
)
def test_direct_article_calls_fail_instead_of_faking_success(publisher, kwargs):
    with pytest.raises(NotImplementedError, match="暂未实现可验证的长文发布"):
        publisher(**kwargs)


def test_xhs_dispatch_article_is_rejected_before_uploader():
    with pytest.raises(NotImplementedError, match="小红书暂未实现可验证的长文发布"):
        platform_registry.dispatch_publish(
            1,
            title="标题",
            files=[],
            tags=[],
            account_list=[],
            contentType="article",
        )
