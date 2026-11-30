# -*- coding: utf-8 -*-
"""作品链接回填：把「平台 + 远端作品 id」还原成运营能直接点开的地址。

为什么需要这一层
----------------
蚁小二的发布链路在拿到远端作品 id 之后会顺手把作品链接回填进任务，
运营在列表里点一下就能到平台核对（"这条到底发出去没有/是不是被限流了"）。
我们原来只存 ``remote_id`` 和平台状态：链接要靠人自己去平台搜标题，
而标题在发布时可能被平台截断或加话题，搜不到就等于没有。

这里只做纯函数映射，不碰数据库、不发请求：
``publish_jobs`` 在写入发布结果/回查结果时调用一次，把结果落到
``publish_items.publish_url``，接口与前端直接读这一列。

口径
----
1. **平台回传的显式链接优先**：适配器/回查结果里如果带 ``post_url`` /
   ``share_url`` / ``h5_url``，一律以它为准（平台自己给的地址最靠得住）。
2. 没有显式链接时按平台模板拼：只用于能由 id 稳定还原的作品页。
3. **拼不出来就留空**，不猜。例如视频号没有公开作品页（后台作品列表是
   动态路由），硬拼一个 404 地址比留空更糟——前端只在有值时才渲染链接。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

#: 平台 → 作品页模板。``{id}`` 会被作品 id 替换。
PLATFORM_URL_TEMPLATES: dict[int, str] = {
    1: "https://www.xiaohongshu.com/explore/{id}",
    3: "https://www.douyin.com/video/{id}",
    4: "https://www.kuaishou.com/short-video/{id}",
    5: "https://weibo.com/detail/{id}",
    6: "https://baijiahao.baidu.com/s?id={id}",
    8: "https://www.youtube.com/watch?v={id}",
}

#: 平台可能给出的显式链接字段（适配器 / 回查结果里的键名不统一）。
URL_FIELDS = (
    "post_url", "postUrl", "share_url", "shareUrl", "work_url", "workUrl",
    "item_url", "itemUrl", "h5_url", "h5Url", "url", "link",
)

#: 平台可能给出的远端作品 id 字段。
ID_FIELDS = (
    "post_id", "postId", "remote_id", "remoteId", "aweme_id", "awemeId",
    "item_id", "itemId", "note_id", "noteId", "mblogid", "object_id", "id",
)


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def is_safe_url(value: str) -> bool:
    """只接受 http(s) 绝对地址，避免把 javascript:/data: 之类塞进前端链接。"""
    text = _text(value)
    if not text:
        return False
    lowered = text.lower()
    return lowered.startswith("http://") or lowered.startswith("https://")


def url_from_payload(payload: Any) -> str:
    """从发布结果里取平台自己给的链接。"""
    if not isinstance(payload, dict):
        return ""
    for key in URL_FIELDS:
        candidate = _text(payload.get(key))
        if is_safe_url(candidate):
            return candidate[:500]
    # 回查结果常把详情放在这些子对象里
    for nested_key in ("verification", "detail", "post", "data", "extra"):
        nested = payload.get(nested_key)
        if isinstance(nested, dict):
            found = url_from_payload(nested)
            if found:
                return found
    return ""


def remote_id_from_payload(payload: Any) -> str:
    """从发布/回查结果里取远端作品 id（字符串形式）。"""
    if not isinstance(payload, dict):
        return ""
    for key in ID_FIELDS:
        value = _text(payload.get(key))
        if value:
            return value[:200]
    return ""


def build_publish_url(
    platform: int | str | None,
    remote_id: Any = "",
    payload: Any = None,
) -> str:
    """返回作品链接；平台没有稳定作品页或缺少 id 时返回空串。"""
    explicit = url_from_payload(payload)
    if explicit:
        return explicit
    identifier = _text(remote_id) or remote_id_from_payload(payload)
    if not identifier:
        return ""
    try:
        platform_id = int(platform or 0)
    except (TypeError, ValueError):
        return ""
    template = PLATFORM_URL_TEMPLATES.get(platform_id)
    if not template:
        return ""
    # id 只允许出现在路径/查询里，做一次最小转义
    return template.replace("{id}", quote(identifier, safe=""))


def supports_link(platform: int | str | None) -> bool:
    """该平台是否能由 id 还原出作品页（前端可据此决定要不要显示列）。"""
    try:
        return int(platform or 0) in PLATFORM_URL_TEMPLATES
    except (TypeError, ValueError):
        return False


def _selftest() -> None:  # pragma: no cover - 手工排查用
    print(build_publish_url(3, "7300000000000000000"))
    print(build_publish_url(1, "", {"post_url": "https://www.xiaohongshu.com/explore/abc"}))
    print(build_publish_url(2, "123"))  # 视频号没有公开作品页 → 空
    print(build_publish_url(6, "", {"id": "987654321"}))


if __name__ == "__main__":  # pragma: no cover
    _selftest()
