"""平台适配器注册表。

以前新增一个平台要改三处：postVideo.py 加函数、publish_jobs._run_job 加
elif、sau_backend.postVideoBatch 加 case。漏改任何一处就会出现
"新平台发不出去"或"参数错位"这类难查的问题。

这里把平台元数据与发布入口收敛到一张表：

- PLATFORM_META：平台能力与限制（是否支持定时、标题/话题上限等），
  compliance.py 与前端展示都从这里取，避免规则散落多处。
- PUBLISHERS：type -> 发布函数，函数统一接收一个 kwargs 字典。

新增平台只需要在 PLATFORM_META 和 PUBLISHERS 各加一条。
"""
from __future__ import annotations

from typing import Any, Callable

# ---------------------------------------------------------------- 平台元数据
#
# title_max / tags_max / desc_max 必须与前端 PublishCenter.vue 的
# PLATFORM_TITLE_MAX 以及后端 compliance.PLATFORM_RULES 保持一致。
PLATFORM_META: dict[int, dict[str, Any]] = {
    1: {
        "name": "小红书",
        "supports_timer": True,
        "supports_draft": False,
        # 能否在发布后回查平台作品状态（只有回查到 published/success 才算成功）
        "verification_supported": True,
        "supports_image_text": True,
        # 上游小红书只提供视频和图片笔记，图片笔记要求至少一张图片。
        # 当前仓库没有可验证的纯文本长文适配器，不能对外声明支持。
        "supports_article": False,
        "supports_remote_manage": True,
        "title_max": 30,
        "tags_max": 10,
        "desc_max": 1000,
    },
    2: {
        "name": "视频号",
        "supports_timer": True,
        "supports_draft": True,
        "verification_supported": True,
        "supports_image_text": True,
        "supports_article": False,
        "supports_remote_manage": True,
        "title_max": 30,
        "tags_max": 8,
        "desc_max": 1000,
    },
    3: {
        "name": "抖音",
        "supports_timer": True,
        "supports_draft": False,
        "verification_supported": True,
        "supports_image_text": True,
        "supports_article": False,
        "supports_remote_manage": True,
        "title_max": 55,
        "tags_max": 10,
        "desc_max": 1000,
    },
    4: {
        "name": "快手",
        "supports_timer": True,
        "supports_draft": False,
        # 还没有实现远端作品回查：发布后只能记为"已提交，未验证"
        "verification_supported": False,
        "supports_image_text": False,
        "supports_article": False,
        "supports_remote_manage": False,
        "title_max": 30,
        "tags_max": 8,
        "desc_max": 1000,
    },
    5: {
        "name": "微博",
        # 微博 uploader 没有 publish_strategy 概念，内部不读 publish_date，
        # 所以这个平台实际不支持定时。
        "supports_timer": False,
        "supports_draft": False,
        "verification_supported": False,
        "supports_image_text": False,
        # 当前微博适配器只实现视频发布；长文不能仅靠本地构造 submitted。
        "supports_article": False,
        "supports_remote_manage": False,
        "title_max": 30,
        "tags_max": 8,
        "desc_max": 1000,
    },
    6: {
        "name": "百家号",
        "supports_timer": False,
        "supports_draft": False,
        "verification_supported": False,
        "supports_image_text": False,
        # 当前百家号适配器只实现视频发布；长文不能仅靠本地构造 submitted。
        "supports_article": False,
        "supports_remote_manage": False,
        "title_max": 30,
        "tags_max": 8,
        "desc_max": 1000,
    },
    # ---- 2026-11-30 扩矩阵：仓库里本来就有适配器，只是一直没接进注册表 ----
    7: {
        "name": "虎扑",
        "supports_timer": False,
        "supports_draft": False,
        "verification_supported": False,
        "supports_image_text": False,
        "supports_article": False,
        "supports_remote_manage": False,
        # uploader 内部 max_title_length=40 / min_title_length=4
        "title_max": 40,
        "tags_max": 8,
        "desc_max": 1000,
    },
    8: {
        "name": "YouTube",
        "supports_timer": False,
        "supports_draft": False,
        "verification_supported": False,
        "supports_image_text": False,
        "supports_article": False,
        "supports_remote_manage": False,
        # YouTube 标题上限 100 字符、简介 5000 字符
        "title_max": 100,
        "tags_max": 15,
        "desc_max": 5000,
    },
    9: {
        "name": "TikTok",
        "supports_timer": False,
        "supports_draft": False,
        "verification_supported": False,
        "supports_image_text": False,
        "supports_article": False,
        "supports_remote_manage": False,
        # 文案按英文站点口径：标题进 caption，2200 字符上限
        "title_max": 100,
        "tags_max": 10,
        "desc_max": 2200,
    },
    10: {
        "name": "支付宝生活号",
        "supports_timer": False,
        "supports_draft": False,
        "verification_supported": False,
        "supports_image_text": False,
        "supports_article": False,
        "supports_remote_manage": False,
        "title_max": 30,
        "tags_max": 8,
        "desc_max": 1000,
    },
}

PLATFORM_NAMES: dict[int, str] = {k: v["name"] for k, v in PLATFORM_META.items()}

# 平台是否支持"API 直发"（RPA 只负责传文件，创建作品走平台自己的接口）。
# 视频号的文件上传仍走 RPA，但上传完成后的 post_create 可以由账号模板回放；
# 发布器只对普通即时视频启用，复杂表单选项继续使用 RPA。
SUPPORTS_API_PUBLISH: frozenset[int] = frozenset({1, 2, 3})


def get_platform_meta(platform_type: int) -> dict[str, Any]:
    """取平台元数据；未知平台给一个保守的默认值。"""
    return PLATFORM_META.get(
        int(platform_type or 0),
        {
            "name": "未知平台",
            "supports_timer": False,
            "supports_draft": False,
            "verification_supported": False,
            "supports_image_text": False,
            "supports_article": False,
            "supports_remote_manage": False,
            "title_max": 30,
            "tags_max": 8,
            "desc_max": 1000,
        },
    )


def platform_name(platform_type: int) -> str:
    return get_platform_meta(platform_type)["name"]


def supports_timer(platform_type: int) -> bool:
    return bool(get_platform_meta(platform_type)["supports_timer"])


def supports_verification(platform_type: int) -> bool:
    """该平台是否支持发布后回查作品状态。

    不支持回查的平台不能被判定为"发布成功"：只能记为"已提交，未验证"，
    否则状态机会在 24 小时后把实际已发布的作品判成失败。
    """
    return bool(get_platform_meta(platform_type).get("verification_supported"))


def supports_image_text(platform_type: int) -> bool:
    return bool(get_platform_meta(platform_type).get("supports_image_text"))


def supports_article(platform_type: int) -> bool:
    """该平台是否支持长文（publishArticle）体裁（对齐蚁小二三件套）。"""
    return bool(get_platform_meta(platform_type).get("supports_article"))


def article_platforms() -> list[int]:
    """支持长文的平台列表（给后端校验与前端提示用）。"""
    return [key for key, meta in PLATFORM_META.items() if meta.get("supports_article")]


def supports_remote_manage(platform_type: int) -> bool:
    return bool(get_platform_meta(platform_type).get("supports_remote_manage"))


def supports_api_publish(platform_type: int) -> bool:
    """该平台能否使用"API 直发"（RPA 传文件 + 接口创建作品）。"""
    try:
        return int(platform_type) in SUPPORTS_API_PUBLISH
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------- 发布入口
#
# 每个函数接收同一套 kwargs：
#   title, files, tags, account_list, category, enableTimer,
#   videosPerDay, dailyTimes, startDays, desc, isDraft,
#   thumbnail, productLink, productTitle
#
# 平台不支持的字段传进去也不会出错——对应的 post_video_* 函数会忽略它们。

def _publish_xhs(**kw):
    from myUtils.postVideo import post_video_xhs
    if kw.get("contentType") == "article":
        from myUtils.postVideo import post_article_xhs

        return post_article_xhs(
            title=kw["title"], tags=kw["tags"],
            account_file=kw["account_list"], category=kw.get("category"),
            enableTimer=kw.get("enableTimer"), videos_per_day=kw.get("videosPerDay") or 1,
            daily_times=kw.get("dailyTimes"), start_days=kw.get("startDays") or 0,
            desc=kw.get("desc", ""),
        )
    if kw.get("contentType") == "image-text":
        from myUtils.postVideo import post_note_xhs

        return post_note_xhs(
            title=kw["title"], files=kw["files"], tags=kw["tags"],
            account_file=kw["account_list"], category=kw.get("category"),
            enableTimer=kw.get("enableTimer"), videos_per_day=kw.get("videosPerDay") or 1,
            daily_times=kw.get("dailyTimes"), start_days=kw.get("startDays") or 0,
            desc=kw.get("desc", ""),
        )
    return post_video_xhs(
        title=kw["title"], files=kw["files"], tags=kw["tags"],
        account_file=kw["account_list"], category=kw.get("category"),
        enableTimer=kw.get("enableTimer"), videos_per_day=kw.get("videosPerDay") or 1,
        daily_times=kw.get("dailyTimes"), start_days=kw.get("startDays") or 0,
        desc=kw.get("desc", ""),
    )


def _publish_tencent(**kw):
    if kw.get("contentType") == "image-text":
        from myUtils.postVideo import post_note_tencent
        return post_note_tencent(
            title=kw["title"], files=kw["files"], tags=kw["tags"],
            account_file=kw["account_list"], category=kw.get("category"),
            enableTimer=kw.get("enableTimer"), videos_per_day=kw.get("videosPerDay") or 1,
            daily_times=kw.get("dailyTimes"), start_days=kw.get("startDays") or 0,
            is_draft=bool(kw.get("isDraft")), desc=kw.get("desc", ""),
            collection_name=kw.get("collectionName") or kw.get("collection"),
            mentions=kw.get("mentions"), location_name=kw.get("locationName"),
            poi_id=kw.get("poiId"), bgm_name=kw.get("bgmName"),
            product_link=kw.get("productLink", ""), product_title=kw.get("productTitle", ""),
            shop_product_id=kw.get("shopProductId"), content_label=kw.get("contentLabel"),
        )
    from myUtils.postVideo import post_video_tencent
    return post_video_tencent(
        title=kw["title"], files=kw["files"], tags=kw["tags"],
        account_file=kw["account_list"], category=kw.get("category"),
        enableTimer=kw.get("enableTimer"), videos_per_day=kw.get("videosPerDay") or 1,
        daily_times=kw.get("dailyTimes"), start_days=kw.get("startDays") or 0,
        is_draft=bool(kw.get("isDraft")), desc=kw.get("desc", ""),
        collection_name=kw.get("collectionName") or kw.get("collection"),
        mentions=kw.get("mentions"), location_name=kw.get("locationName"),
        poi_id=kw.get("poiId"), bgm_name=kw.get("bgmName"),
        product_link=kw.get("productLink", ""), product_title=kw.get("productTitle", ""),
        shop_product_id=kw.get("shopProductId"), content_label=kw.get("contentLabel"),
    )


def _publish_douyin(**kw):
    from myUtils.postVideo import post_video_DouYin
    if kw.get("contentType") == "image-text":
        from myUtils.postVideo import post_note_DouYin

        return post_note_DouYin(
            title=kw["title"], files=kw["files"], tags=kw["tags"],
            account_file=kw["account_list"], category=kw.get("category"),
            enableTimer=kw.get("enableTimer"), videos_per_day=kw.get("videosPerDay") or 1,
            daily_times=kw.get("dailyTimes"), start_days=kw.get("startDays") or 0,
            desc=kw.get("desc", ""),
        )
    return post_video_DouYin(
        title=kw["title"], files=kw["files"], tags=kw["tags"],
        account_file=kw["account_list"], category=kw.get("category"),
        enableTimer=kw.get("enableTimer"), videos_per_day=kw.get("videosPerDay") or 1,
        daily_times=kw.get("dailyTimes"), start_days=kw.get("startDays") or 0,
        thumbnail_path=kw.get("thumbnail", ""),
        productLink=kw.get("productLink", ""), productTitle=kw.get("productTitle", ""),
        desc=kw.get("desc", ""),
    )


def _publish_kuaishou(**kw):
    from myUtils.postVideo import post_video_ks
    return post_video_ks(
        title=kw["title"], files=kw["files"], tags=kw["tags"],
        account_file=kw["account_list"], category=kw.get("category"),
        enableTimer=kw.get("enableTimer"), videos_per_day=kw.get("videosPerDay") or 1,
        daily_times=kw.get("dailyTimes"), start_days=kw.get("startDays") or 0,
        desc=kw.get("desc", ""),
    )


def _publish_weibo(**kw):
    from publish_jobs import _ensure_thumbnail
    if kw.get("contentType") == "article":
        from myUtils.postVideo import post_article_weibo
        return post_article_weibo(
            title=kw["title"], tags=kw["tags"],
            account_file=kw["account_list"], desc=kw.get("desc", ""),
            collection_name=kw.get("collectionName") or kw.get("collection"),
        )
    from myUtils.postVideo import post_video_weibo
    return post_video_weibo(
        title=kw["title"], files=kw["files"], tags=kw["tags"],
        account_file=kw["account_list"], publish_date=0,
        desc=kw.get("desc", ""),
        thumbnail_path=_ensure_thumbnail(kw["files"], kw),
    )


def _publish_baijiahao(**kw):
    from publish_jobs import _ensure_thumbnail
    if kw.get("contentType") == "article":
        from myUtils.postVideo import post_article_baijiahao
        return post_article_baijiahao(
            title=kw["title"], tags=kw["tags"],
            account_file=kw["account_list"], desc=kw.get("desc", ""),
        )
    from myUtils.postVideo import post_video_baijiahao
    return post_video_baijiahao(
        title=kw["title"], files=kw["files"], tags=kw["tags"],
        account_file=kw["account_list"], publish_date=0,
        desc=kw.get("desc", ""),
        thumbnail_path=_ensure_thumbnail(kw["files"], kw),
    )


PUBLISHERS: dict[int, Callable[..., None]] = {
    1: _publish_xhs,
    2: _publish_tencent,
    3: _publish_douyin,
    4: _publish_kuaishou,
    5: _publish_weibo,
    6: _publish_baijiahao,
    7: lambda **kw: _publish_simple(7, **kw),
    8: lambda **kw: _publish_simple(8, **kw),
    9: lambda **kw: _publish_simple(9, **kw),
    10: lambda **kw: _publish_simple(10, **kw),
}


def _publish_simple(platform: int, **kw) -> list[dict]:
    """虎扑 / YouTube / TikTok / 支付宝生活号：单文件单账号，无定时/草稿语义。

    封面沿用微博/百家号那条链：``_ensure_thumbnail`` 会校验传入的封面、
    必要时从视频首帧生成，返回可直接交给 uploader 的路径。不这么做的话，
    前端传进来的裸文件名在 uploader 里会被当成相对路径解析失败。
    """
    from publish_jobs import _ensure_thumbnail

    from myUtils.postVideo import post_video_simple

    return post_video_simple(
        platform,
        title=kw["title"],
        files=kw["files"],
        tags=kw["tags"],
        account_file=kw["account_list"],
        desc=kw.get("desc", ""),
        thumbnail_path=_ensure_thumbnail(kw["files"], kw),
    )


def get_publisher(platform_type: int) -> Callable[..., None]:
    """按平台类型取发布函数；未知平台抛 ValueError。"""
    try:
        key = int(platform_type)
    except (TypeError, ValueError):
        raise ValueError(f"invalid platform type: {platform_type!r}") from None
    fn = PUBLISHERS.get(key)
    if fn is None:
        raise ValueError(f"unsupported platform type: {key}")
    return fn


def dispatch_publish(platform_type: int, **kw) -> None:
    """统一分发入口。publish_jobs 与 sau_backend 都走这里。"""
    return get_publisher(platform_type)(**kw)
