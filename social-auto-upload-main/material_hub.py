# -*- coding: utf-8 -*-
"""素材搜索中台（Material Hub）—— 关键词 → 跨平台素材条目。

现状
----
本项目原有素材链路只有一条：**本地上传 → file_records → 发布**（见 ``material_ops.py``）。
没有任何"按关键词去平台搜索引擎里捞内容"的模块，所以「说一句漓江，返回抖音/小红书/
视频号里漓江的图片和视频」这件事，当前代码做不到。

这个模块补的就是那一层，形态和 ``material_ops`` 一致：独立 SQLite 表 + ``register(app)``，
不改任何既有文件。

设计要点
--------
1. **抓取方式：响应拦截，而不是自己算签名。**
   抖音 ``a_bogus``、小红书 ``x-s/x-t``、快手 ``__NS_sig3`` 都是前端 JS 现算的。
   自己复现等于跟着平台改版天天修。这里复用项目已有的"已登录持久化浏览器上下文"
   （``utils/account_browser.open_persistent_account_context_sync``），打开平台的真实
   搜索页，**监听页面自己发出的 XHR 响应并解析 JSON**。签名由平台页面自己完成，
   我们只负责收包和归一化。
2. **归一化：所有平台产出同一个 schema**，``platform`` + ``media_type`` 是必填筛选维度，
   前端只用这两个字段就能实现「只要抖音视频 / 只要小红书图片」。
3. **平台能力分级**（``PLATFORM_CAPABILITY``）：
   - 抖音、小红书、微博、快手：可采集，需要（微博除外）对应平台已登录账号。
   - 视频号：**没有可用的 Web 搜索接口**，只能人工/客户端侧采集，这里显式标 unsupported，
     不假装能搜。

对外接口
--------
- CLI：``python material_hub.py selftest`` 跑离线解析自检；
       ``python material_hub.py search --platform douyin --keyword 漓江 --media-type video``
- Flask：``register(app)`` 挂 ``/hub/search``、``/hub/items``、``/hub/platforms``
- Python：``search(platform, keyword, media_type=None, limit=20)`` → ``list[dict]``
"""
from __future__ import annotations

import sys

import conf_bootstrap  # noqa: F401 - 首次运行自动从 conf.example.py 生成 conf.py

import argparse
import html
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from conf import BASE_DIR
from db_utils import connect
import access_scope

DB = Path(BASE_DIR) / "db" / "database.db"
COOKIE_DIR = Path(BASE_DIR) / "cookies"

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)


def _configure_stdio() -> None:
    """Keep emoji in platform titles from crashing a GBK Windows console."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass


_configure_stdio()

MEDIA_IMAGE = "image"
MEDIA_VIDEO = "video"
MEDIA_ARTICLE = "article"
MEDIA_TYPES = (MEDIA_IMAGE, MEDIA_VIDEO, MEDIA_ARTICLE)

#: 前端/CLI 传过来的叫法归一：只要写"图片"/"视频"/"pic"都能认。
MEDIA_ALIAS = {
    "pic": MEDIA_IMAGE, "photo": MEDIA_IMAGE, "img": MEDIA_IMAGE,
    "图片": MEDIA_IMAGE, "图文": MEDIA_IMAGE, "image_note": MEDIA_IMAGE,
    "vid": MEDIA_VIDEO, "视频": MEDIA_VIDEO, "movie": MEDIA_VIDEO,
    "note": MEDIA_ARTICLE, "文章": MEDIA_ARTICLE,
}


def normalize_media_type(value: str) -> str:
    key = str(value or "").strip().lower()
    key = MEDIA_ALIAS.get(key, MEDIA_ALIAS.get(str(value or "").strip(), key))
    return key if key in MEDIA_TYPES else MEDIA_VIDEO

#: 平台 → 能力分级。unsupported 的平台不编造结果，直接返回空并给出原因。
PLATFORM_CAPABILITY: dict[str, dict[str, Any]] = {
    "douyin": {
        "name": "抖音",
        "supported": True,
        "need_login": True,
        "public_fallback": True,
        "media_types": (MEDIA_VIDEO, MEDIA_IMAGE),
        "note": "登录后实时搜索；未登录时自动搜公开图片索引",
    },
    "xiaohongshu": {
        "name": "小红书",
        "supported": True,
        "need_login": True,
        "public_fallback": True,
        "media_types": (MEDIA_IMAGE, MEDIA_VIDEO),
        "note": "登录后实时搜索；未登录时自动搜公开图片索引",
    },
    "weibo": {
        "name": "微博",
        "supported": True,
        "need_login": False,
        "media_types": (MEDIA_IMAGE, MEDIA_VIDEO),
        "note": "m.weibo.cn 公开 container API，无需登录",
    },
    "kuaishou": {
        "name": "快手",
        "supported": True,
        "need_login": True,
        "public_fallback": True,
        "media_types": (MEDIA_VIDEO, MEDIA_IMAGE),
        "note": "登录后实时搜索；未登录时自动搜公开图片索引",
    },
    "tencent": {
        "name": "视频号",
        "supported": False,
        "need_login": True,
        "media_types": (MEDIA_VIDEO,),
        "note": (
            "视频号没有 Web 搜索入口：channels.weixin.qq.com 只有助手后台，"
            "微信搜一搜也不索引视频号视频流。可行路径只有 PC 微信客户端 UI 自动化，"
            "或人工导出清单后走 /hub/items 导入。"
        ),
    },
}

#: 平台别名 —— 与 ``account_store.PLATFORMS`` 的 key 对齐（视频号在那里叫 tencent）。
PLATFORM_ALIAS = {
    "channels": "tencent",
    "shipinhao": "tencent",
    "video_account": "tencent",
    "xhs": "xiaohongshu",
    "redbook": "xiaohongshu",
    "dy": "douyin",
    "ks": "kuaishou",
    "wb": "weibo",
}


def normalize_platform(name: str) -> str:
    key = str(name or "").strip().lower()
    return PLATFORM_ALIAS.get(key, key)


# --------------------------------------------------------------------------- DB
def init_db() -> None:
    with connect(DB, timeout=30) as c:
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS hub_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL,
                item_id TEXT NOT NULL,
                media_type TEXT NOT NULL DEFAULT 'video',
                title TEXT DEFAULT '',
                author TEXT DEFAULT '',
                author_id TEXT DEFAULT '',
                cover_url TEXT DEFAULT '',
                page_url TEXT DEFAULT '',
                duration_ms INTEGER DEFAULT 0,
                like_count INTEGER DEFAULT 0,
                comment_count INTEGER DEFAULT 0,
                publish_time TEXT DEFAULT '',
                keyword TEXT DEFAULT '',
                source_account TEXT DEFAULT '',
                raw TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(platform, item_id)
            )
            """
        )
        cols = {r["name"] for r in c.execute("PRAGMA table_info(hub_items)").fetchall()}
        for col, ddl in (
            ("media_url", "ALTER TABLE hub_items ADD COLUMN media_url TEXT DEFAULT ''"),
            ("local_path", "ALTER TABLE hub_items ADD COLUMN local_path TEXT DEFAULT ''"),
            ("material_id", "ALTER TABLE hub_items ADD COLUMN material_id INTEGER DEFAULT 0"),
        ):
            if col not in cols:
                c.execute(ddl)
        c.execute("CREATE INDEX IF NOT EXISTS idx_hub_filter ON hub_items(platform, media_type)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_hub_kw ON hub_items(keyword)")
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS hub_queries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword TEXT NOT NULL,
                platforms TEXT DEFAULT '',
                media_types TEXT DEFAULT '',
                requested INTEGER DEFAULT 0,
                collected INTEGER DEFAULT 0,
                errors TEXT DEFAULT '',
                started_at TEXT NOT NULL,
                finished_at TEXT DEFAULT ''
            )
            """
        )


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def upsert_items(items: list[dict[str, Any]]) -> int:
    """按 (platform, item_id) 去重写入，返回新增条数。"""
    if not items:
        return 0
    added = 0
    with connect(DB, timeout=30) as c:
        for it in items:
            cur = c.execute(
                """
                INSERT INTO hub_items (platform, item_id, media_type, title, author, author_id,
                    cover_url, page_url, media_url, duration_ms, like_count, comment_count, publish_time,
                    keyword, source_account, raw, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(platform, item_id) DO UPDATE SET
                    title=excluded.title,
                    cover_url=excluded.cover_url,
                    media_url=CASE WHEN excluded.media_url!='' THEN excluded.media_url ELSE hub_items.media_url END,
                    like_count=excluded.like_count,
                    comment_count=excluded.comment_count
                """,
                (
                    it.get("platform", ""),
                    it.get("item_id", ""),
                    it.get("media_type", MEDIA_VIDEO),
                    it.get("title", ""),
                    it.get("author", ""),
                    it.get("author_id", ""),
                    it.get("cover_url", ""),
                    it.get("page_url", ""),
                    it.get("media_url", ""),
                    int(it.get("duration_ms") or 0),
                    int(it.get("like_count") or 0),
                    int(it.get("comment_count") or 0),
                    it.get("publish_time", ""),
                    it.get("keyword", ""),
                    it.get("source_account", ""),
                    (json.dumps(it.get("raw"), ensure_ascii=False) if it.get("raw") else ""),
                    _now(),
                ),
            )
            if cur.rowcount:
                added += 1
    return added


def _filter_clause(
    keyword: str = "",
    platforms: list[str] | None = None,
    media_types: list[str] | None = None,
) -> tuple[str, list[Any]]:
    where, args = [], []
    if keyword:
        where.append("(keyword LIKE ? OR title LIKE ?)")
        args += [f"%{keyword}%", f"%{keyword}%"]
    if platforms:
        where.append("platform IN (%s)" % ",".join("?" * len(platforms)))
        args += platforms
    if media_types:
        where.append("media_type IN (%s)" % ",".join("?" * len(media_types)))
        args += media_types
    return ((" WHERE " + " AND ".join(where)) if where else ""), args


def count_items(
    *,
    keyword: str = "",
    platforms: list[str] | None = None,
    media_types: list[str] | None = None,
) -> int:
    """筛选条件下的总数。分页要它，否则前端只能显示"当前页多少条"。"""
    clause, args = _filter_clause(keyword, platforms, media_types)
    with connect(DB, timeout=30) as c:
        return int(c.execute("SELECT COUNT(1) FROM hub_items" + clause, args).fetchone()[0] or 0)


def query_items(
    *,
    keyword: str = "",
    platforms: list[str] | None = None,
    media_types: list[str] | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """按关键词 / 平台 / 格式筛选。前端筛选栏直接落这三个参数。"""
    clause, args = _filter_clause(keyword, platforms, media_types)
    sql = "SELECT * FROM hub_items" + clause + " ORDER BY like_count DESC, id DESC LIMIT ? OFFSET ?"
    args = [*args, max(1, min(int(limit), 1000)), max(0, int(offset))]
    with connect(DB, timeout=30) as c:
        rows = c.execute(sql, args).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item.pop("raw", None)
        out.append(item)
    return out


# ------------------------------------------------------------------ 归一化模型
def make_item(
    *,
    platform: str,
    item_id: str,
    media_type: str,
    title: str = "",
    author: str = "",
    author_id: str = "",
    cover_url: str = "",
    page_url: str = "",
    media_url: str = "",
    duration_ms: int = 0,
    like_count: int = 0,
    comment_count: int = 0,
    publish_time: str = "",
    keyword: str = "",
    raw: Any = None,
) -> dict[str, Any]:
    if media_type not in MEDIA_TYPES:
        media_type = MEDIA_VIDEO
    return {
        "platform": platform,
        "item_id": str(item_id),
        "media_type": media_type,
        "title": title or "",
        "author": author or "",
        "author_id": str(author_id or ""),
        "cover_url": cover_url or "",
        "page_url": page_url or "",
        "media_url": media_url or "",
        "duration_ms": int(duration_ms or 0),
        "like_count": int(like_count or 0),
        "comment_count": int(comment_count or 0),
        "publish_time": publish_time or "",
        "keyword": keyword,
        "raw": raw,
    }


def _ts(value: Any) -> str:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return ""
    if n > 10**12:  # 毫秒
        n //= 1000
    if n <= 0:
        return ""
    return datetime.fromtimestamp(n).strftime("%Y-%m-%d %H:%M:%S")


def _pick_url(obj: Any) -> str:
    """抖音/小红书的封面字段经常是 list / dict 混着来，统一取出第一张。"""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, list):
        for x in obj:
            u = _pick_url(x)
            if u:
                return u
        return ""
    if isinstance(obj, dict):
        for key in ("url_default", "url_list", "url_pre", "url", "master_url", "stream",
                    "h264", "h265", "large", "info_list", "uri", "urls", "origin_url"):
            if key in obj:
                u = _pick_url(obj[key])
                if u:
                    return u
    return ""


# ------------------------------------------------------------------ 平台解析器
def parse_douyin(payload: Any, keyword: str = "") -> list[dict[str, Any]]:
    """解析 /aweme/v1/web/general/search/single/ 或 search/item/ 的响应体。"""
    out: list[dict[str, Any]] = []
    data = (payload or {}).get("data") or []
    for row in data:
        info = row.get("aweme_info") or row.get("aweme") or {}
        if not info:
            continue
        aweme_id = str(info.get("aweme_id") or "")
        if not aweme_id:
            continue
        images = info.get("images") or []
        media_type = MEDIA_IMAGE if images else MEDIA_VIDEO
        cover = ""
        media_url = ""
        if media_type == MEDIA_IMAGE:
            cover = _pick_url(images[0].get("url_list") if isinstance(images[0], dict) else images[0])
            media_url = cover
        else:
            cover = _pick_url((info.get("video") or {}).get("cover"))
            media_url = _pick_url((info.get("video") or {}).get("play_addr"))
        stats = info.get("statistics") or {}
        out.append(
            make_item(
                platform="douyin",
                item_id=aweme_id,
                media_type=media_type,
                title=(info.get("desc") or "").strip(),
                author=((info.get("author") or {}).get("nickname") or ""),
                author_id=((info.get("author") or {}).get("sec_uid") or ""),
                cover_url=cover,
                page_url=f"https://www.douyin.com/video/{aweme_id}",
                media_url=media_url,
                duration_ms=int((info.get("video") or {}).get("duration") or 0),
                like_count=int(stats.get("digg_count") or 0),
                comment_count=int(stats.get("comment_count") or 0),
                publish_time=_ts(info.get("create_time")),
                keyword=keyword,
                raw=None,
            )
        )
    return out


def parse_xiaohongshu(payload: Any, keyword: str = "") -> list[dict[str, Any]]:
    """解析 /api/sns/web/v1/search/notes 的响应体。"""
    out: list[dict[str, Any]] = []
    items = (((payload or {}).get("data") or {}).get("items")) or []
    for row in items:
        card = row.get("note_card") or row.get("note") or {}
        if not card:
            continue
        note_id = str(row.get("id") or card.get("note_id") or "")
        if not note_id:
            continue
        ctype = str(card.get("type") or "").lower()
        media_type = MEDIA_VIDEO if ctype == "video" else MEDIA_IMAGE
        interact = card.get("interact_info") or {}
        author = ((card.get("user") or {}).get("nickname") or (card.get("user") or {}).get("nick_name") or "")
        title = (card.get("display_title") or card.get("title") or "").strip()
        if not title:
            # v2 的视频卡普遍不带 display_title，兜底给个可读标题
            title = f"{author or '小红书用户'}的{'视频' if media_type == MEDIA_VIDEO else '图文'}"
        media_url = ""
        if media_type == MEDIA_VIDEO:
            media_url = _pick_url(((card.get("video") or {}).get("media") or {}).get("stream"))
        if not media_url:
            media_url = _pick_url(card.get("image_list") or card.get("cover"))
        out.append(
            make_item(
                platform="xiaohongshu",
                item_id=note_id,
                media_type=media_type,
                title=title,
                author=author,
                author_id=((card.get("user") or {}).get("user_id") or ""),
                cover_url=_pick_url(card.get("cover") or card.get("image_list")),
                page_url=f"https://www.xiaohongshu.com/explore/{note_id}",
                media_url=media_url,
                duration_ms=0,
                like_count=_count(interact.get("liked_count")),
                comment_count=_count(interact.get("comment_count")),
                publish_time="",
                keyword=keyword,
                raw=None,
            )
        )
    return out


def _count(value: Any) -> int:
    """小红书点赞数是 '1.2万' 这种字符串。"""
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip()
    if not text:
        return 0
    m = re.match(r"^([\d.]+)\s*(万|w|W|亿)?$", text)
    if not m:
        return 0
    num = float(m.group(1))
    unit = m.group(2)
    if unit == "万" or unit in ("w", "W"):
        num *= 10000
    elif unit == "亿":
        num *= 100000000
    return int(num)


def parse_weibo(payload: Any, keyword: str = "") -> list[dict[str, Any]]:
    """解析 m.weibo.cn/api/container/getIndex?containerid=100103type=1&q=xx 的 cards。"""
    out: list[dict[str, Any]] = []
    cards = ((payload or {}).get("data") or {}).get("cards") or []
    for card in cards:
        for mblog in (((card.get("card_group")) or []) if card.get("card_group") else [card]):
            blog = mblog.get("mblog") or {}
            if not blog:
                continue
            bid = str(blog.get("id") or blog.get("mid") or "")
            if not bid:
                continue
            pics = blog.get("pics") or []
            page_info = blog.get("page_info") or {}
            media_type = MEDIA_VIDEO if page_info.get("type") == "video" else MEDIA_IMAGE
            media_info = page_info.get("media_info") or {}
            media_url = ""
            if media_type == MEDIA_VIDEO:
                media_url = (
                    media_info.get("stream_url")
                    or media_info.get("mp4_720p_mp4")
                    or media_info.get("mp4_hd_url")
                    or ""
                )
            if not media_url and pics and isinstance(pics[0], dict):
                media_url = _pick_url(pics[0].get("large") or pics[0].get("url"))
            out.append(
                make_item(
                    platform="weibo",
                    item_id=bid,
                    media_type=media_type,
                    title=re.sub(r"<[^>]+>", "", str(blog.get("text") or "")).strip(),
                    author=((blog.get("user") or {}).get("screen_name") or ""),
                    author_id=str((blog.get("user") or {}).get("id") or ""),
                    cover_url=_pick_url(pics[0].get("url") if pics and isinstance(pics[0], dict) else ""),
                    page_url=f"https://m.weibo.cn/detail/{bid}",
                    media_url=media_url,
                    duration_ms=int((page_info.get("media_info") or {}).get("duration") or 0),
                    like_count=_count(blog.get("attitudes_count")),
                    comment_count=_count(blog.get("comments_count")),
                    publish_time=_weibo_time(blog.get("created_at")),
                    keyword=keyword,
                    raw=None,
                )
            )
    return out


def _weibo_time(value: Any) -> str:
    text = str(value or "")
    try:
        return datetime.strptime(text, "%a %b %d %H:%M:%S %z %Y").strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return ""


def parse_kuaishou(payload: Any, keyword: str = "") -> list[dict[str, Any]]:
    """解析快手搜索页 /rest/wd/photo/search 的响应体（feeds 数组）。"""
    out: list[dict[str, Any]] = []
    feeds = ((payload or {}).get("data") or {}).get("feeds") or (payload or {}).get("feeds") or []
    for feed in feeds:
        photo = feed.get("photo") or feed
        pid = str(photo.get("id") or photo.get("photo_id") or "")
        if not pid:
            continue
        out.append(
            make_item(
                platform="kuaishou",
                item_id=pid,
                media_type=MEDIA_VIDEO,
                title=(photo.get("caption") or "").strip(),
                author=((feed.get("author") or {}).get("name") or ""),
                author_id=str((feed.get("author") or {}).get("id") or ""),
                cover_url=_pick_url(photo.get("coverUrl") or photo.get("cover")),
                page_url=f"https://www.kuaishou.com/short-video/{pid}",
                media_url=_pick_url(photo.get("photoUrl") or photo.get("srcNoMark") or ""),
                duration_ms=int(photo.get("duration") or 0),
                like_count=_count((photo.get("realLikeCount") if "realLikeCount" in photo else photo.get("likeCount"))),
                comment_count=_count(photo.get("commentCount")),
                publish_time=_ts(photo.get("timestamp")),
                keyword=keyword,
                raw=None,
            )
        )
    return out


PARSERS: dict[str, Callable[[Any, str], list[dict[str, Any]]]] = {
    "douyin": parse_douyin,
    "xiaohongshu": parse_xiaohongshu,
    "weibo": parse_weibo,
    "kuaishou": parse_kuaishou,
}


# 公开图片索引兜底：平台官方搜索在未登录时明确要求登录，但站内帖子仍会被
# 公开图片搜索收录。这里只使用索引返回的公开标题、帖子链接和图片地址，不要求
# 账号 Cookie；登录账号仍然优先走下面的平台实时搜索。
PUBLIC_IMAGE_SEARCH_DOMAINS = {
    "douyin": "douyin.com",
    "xiaohongshu": "xiaohongshu.com",
    "kuaishou": "kuaishou.com",
}

_PUBLIC_ITEM_PATHS = {
    "douyin": re.compile(r"/(?:note|video)/(\d+)"),
    "xiaohongshu": re.compile(r"/(?:discovery/item|explore)/([0-9a-fA-F]+)"),
    "kuaishou": re.compile(r"/(?:short-video|photo)/([A-Za-z0-9_-]+)"),
}

_PUBLIC_SEARCH_HEADERS = {
    "User-Agent": _UA,
    "Accept": "text/html,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://image.so.com/",
}


def _https_url(value: Any) -> str:
    url = html.unescape(str(value or "").strip())
    if url.startswith("//"):
        url = "https:" + url
    elif url.startswith("http://"):
        url = "https://" + url[7:]
    return url


def parse_public_image_item(
    platform: str, row: Any, keyword: str = ""
) -> dict[str, Any] | None:
    """Normalize one public-index image result into the material-hub schema."""
    if not isinstance(row, dict):
        return None
    platform = normalize_platform(platform)
    domain = PUBLIC_IMAGE_SEARCH_DOMAINS.get(platform)
    item_path = _PUBLIC_ITEM_PATHS.get(platform)
    if not domain or not item_path:
        return None

    page_url = _https_url(row.get("link"))
    site = str(row.get("site") or row.get("dspurl") or "").lower()
    if domain not in site and domain not in page_url.lower():
        return None
    match = item_path.search(page_url)
    if not match:
        return None
    item_id = match.group(1)

    title = html.unescape(str(row.get("title") or ""))
    title = re.sub(r'\s+href\s*=.*$', "", title, flags=re.I)
    title = re.sub(r"<[^>]+>", " ", title)
    title = " ".join(title.split())[:500]
    cover = _https_url(
        row.get("thumb_bak") or row.get("thumb") or row.get("img")
    )
    if not title:
        title = f"{PLATFORM_CAPABILITY[platform]['name']}公开图片"
    if not cover:
        return None

    return make_item(
        platform=platform,
        item_id=item_id,
        # 该通道提供的是公开帖子中的图片资源。帖子可能原本带视频，但在没有
        # 登录态时拿不到视频直链，不能把封面图伪装成可下载视频。
        media_type=MEDIA_IMAGE,
        title=title,
        cover_url=cover,
        page_url=page_url,
        media_url=cover,
        keyword=keyword,
        raw={
            "provider": "360-image-search",
            "site": site,
            "original_link": page_url,
        },
    )


def parse_public_image_search(
    payload: Any, platform: str, keyword: str = ""
) -> list[dict[str, Any]]:
    rows = (payload or {}).get("list") or []
    out: list[dict[str, Any]] = []
    for row in rows:
        item = parse_public_image_item(platform, row, keyword)
        if item:
            out.append(item)
    return out


def collect_public_image_search(
    platform: str, keyword: str, *, limit: int = 0
) -> list[dict[str, Any]]:
    """Search public indexed platform posts without an account or cookie."""
    import requests

    platform = normalize_platform(platform)
    domain = PUBLIC_IMAGE_SEARCH_DOMAINS.get(platform)
    if not domain:
        raise ValueError(f"{platform} 没有公开索引搜索通道")

    wanted = max(0, int(limit or 0))
    max_pages = max(
        1,
        int(os.environ.get("FLOWOPS_HUB_PUBLIC_MAX_PAGES", "12") or 12),
    )
    query = f"site:{domain} {keyword}".strip()
    session = requests.Session()
    timeout = (8, 20)

    response = session.get(
        "https://image.so.com/i",
        params={"q": query},
        headers=_PUBLIC_SEARCH_HEADERS,
        timeout=timeout,
    )
    response.raise_for_status()
    response.encoding = "utf-8"
    match = re.search(
        r'<script type="text/data" id="initData">(.*?)</script>',
        response.text,
        re.S,
    )
    if not match:
        raise RuntimeError("公开索引页面结构已变化")
    payload = json.loads(match.group(1))

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    page_count = 0
    while page_count < max_pages:
        page_count += 1
        for item in parse_public_image_search(payload, platform, keyword):
            if item["item_id"] in seen:
                continue
            seen.add(item["item_id"])
            items.append(item)
            if wanted and len(items) >= wanted:
                return items[:wanted]

        rows = payload.get("list") or []
        if payload.get("end") or not rows:
            break
        indexes = [int(row.get("index")) for row in rows if str(row.get("index") or "").isdigit()]
        next_pn = max(indexes) + 1 if indexes else page_count * 100
        params = {
            "q": query,
            "qtag": "",
            "pd": 1,
            "pn": next_pn,
            "correct": query,
            "adstar": 0,
            "tab": "all",
            "sid": payload.get("sid") or "",
            "ras": payload.get("ras") or 0,
            "cn": payload.get("cn") or 0,
            "gn": payload.get("gn") or 0,
            "kn": payload.get("kn") or 0,
            "crn": payload.get("crn") or 0,
            "bxn": payload.get("bxn") or 0,
            "cuben": payload.get("cuben") or 0,
            "pornn": payload.get("pornn") or 0,
            "manun": payload.get("manun") or 0,
            "sn": next_pn,
            "ps": payload.get("ps") or 100,
            "pc": payload.get("pc") or 100,
        }
        response = session.get(
            "https://image.so.com/j",
            params=params,
            headers=_PUBLIC_SEARCH_HEADERS,
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()

    return items[:wanted] if wanted else items

#: 每个平台：搜索页 URL（按格式分档）、要拦的响应 URL 片段
BROWSER_PROBES: dict[str, dict[str, Any]] = {
    "douyin": {
        # 抖音搜索 type：general=综合（含图文）、video=视频
        "url": {
            "both": "https://www.douyin.com/search/{kw}?type=general",
            "video": "https://www.douyin.com/search/{kw}?type=video",
            "image": "https://www.douyin.com/search/{kw}?type=general",
        },
        "match": ("/aweme/v1/web/general/search/single/", "/aweme/v1/web/search/item/"),
        "wait_ms": 4500,
        "scroll_wait_ms": 1500,
        "warmup_url": "https://www.douyin.com/",
    },
    "xiaohongshu": {
        # 2026-11 起搜索接口迁到 so.xiaohongshu.com 且升到 v2；v1 保留兼容。
        # type=51 是图文笔记，type=video 是视频，不带 type 为综合。
        "url": {
            "both": "https://www.xiaohongshu.com/search_result?keyword={kw}",
            # type=video 在 v2 接口上不生效（仍回综合列表），所以视频档走综合页 + 本地过滤
            "video": "https://www.xiaohongshu.com/search_result?keyword={kw}",
            "image": "https://www.xiaohongshu.com/search_result?keyword={kw}&type=51",
        },
        "match": (
            "/api/sns/web/v2/search/notes",
            "/api/sns/web/v1/search/notes",
        ),
        "wait_ms": 4500,
        "scroll_wait_ms": 1900,
        "warmup_url": "https://www.xiaohongshu.com/explore",
    },
    "kuaishou": {
        "url": {
            "both": "https://www.kuaishou.com/search/video?searchKey={kw}",
            "video": "https://www.kuaishou.com/search/video?searchKey={kw}",
            "image": "https://www.kuaishou.com/search/video?searchKey={kw}",
        },
        "match": ("/rest/wd/photo/search", "/graphql"),
        "wait_ms": 4500,
        "scroll_wait_ms": 1800,
        "warmup_url": "https://www.kuaishou.com/",
    },
}


def _search_url(platform: str, keyword: str, media_types: list[str] | None) -> str:
    """按 requested media_types 选搜索页分档：只要视频走视频档，只要图片走图文档。"""
    urls = BROWSER_PROBES[platform]["url"]
    variant = "both"
    if media_types:
        wanted = {normalize_media_type(m) for m in media_types}
        if wanted == {MEDIA_VIDEO}:
            variant = "video"
        elif wanted <= {MEDIA_IMAGE, MEDIA_ARTICLE}:
            variant = "image"
    return urls.get(variant, urls["both"]).format(kw=quote(keyword))


# ------------------------------------------------------------------ 抓取执行
def _in_scope_accounts(platform: str) -> list[dict[str, Any]]:
    """该平台下、当前令牌范围内、且有有效凭据的账号列表。

    账号隔离的第一道防线：不再"按平台扫目录猜"，只认 account_store 里的
    账号行，并同步过 access_scope.account_in_scope 权限范围。
    """
    platform = normalize_platform(platform)
    out: list[dict[str, Any]] = []
    try:
        from account_store import credential_file, get_store, platform_type_of

        store = get_store()
        for acc in store.list(platform_type_of(platform)):
            name = str((acc.get("cookie") or {}).get("name") or "")
            if not name:
                continue
            path = credential_file(store.cookies_dir, name)
            if not path or not path.is_file():
                continue
            if not access_scope.account_in_scope(
                account_id=acc.get("id"),
                account_name=str(acc.get("name") or ""),
                cookie_file=name,
            ):
                continue
            out.append({
                "id": int(acc.get("id") or 0),
                "name": str(acc.get("name") or ""),
                "cookie_name": name,
                "cookie_path": str(path),
            })
    except Exception:
        pass
    return out


def resolve_account(platform: str, account_id: Any = None) -> dict[str, Any] | None:
    """按平台解析一个采集账号；account_id 缺省时不自动挑第一个。

    account_id 可以是账号 id / 账号名 / Cookie 文件名（与权限范围对齐）。
    解析不到、不在范围内或凭据缺失时返回 None，由调用方决定是否走公开
    索引或报"未指定账号"。
    """
    platform = normalize_platform(platform)
    if account_id is None or str(account_id).strip() == "":
        return None
    wanted = str(account_id).strip()
    for acc in _in_scope_accounts(platform):
        if (
            str(acc["id"]) == wanted
            or acc["name"] == wanted
            or acc["cookie_name"] == wanted
            or Path(acc["cookie_name"]).stem == wanted
        ):
            return acc
    return None


def _any_account_in_scope(platform: str) -> bool:
    """平台是否有范围内可用的账号（给平台能力面板用，不涉及身份选择）。"""
    return bool(_in_scope_accounts(platform))


def _cookie_for(platform: str) -> Path | None:
    """兼容旧调用：返回范围内第一个账号的凭据路径。

    仅供"该平台是否有可用账号"这类探测使用；采集入口不再依赖它选账号。
    """
    accounts = _in_scope_accounts(platform)
    return Path(accounts[0]["cookie_path"]) if accounts else None


def _normalize_cookies(raw: Any) -> list[dict[str, Any]]:
    """storage_state 里的 cookie 直接喂 ``add_cookies``，先把字段规范化。"""
    out: list[dict[str, Any]] = []
    same_site_map = {
        "no_restriction": "None", "none": "None", "unspecified": "Lax",
        "lax": "Lax", "strict": "Strict",
    }
    for c in raw or []:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "")
        domain = str(c.get("domain") or "")
        if not name or not domain:
            continue
        item: dict[str, Any] = {
            "name": name,
            "value": str(c.get("value") or ""),
            "domain": domain,
            "path": str(c.get("path") or "/"),
            "sameSite": same_site_map.get(str(c.get("sameSite") or "").lower(), "Lax"),
        }
        if c.get("expires") is not None:
            item["expires"] = float(c["expires"])
        if c.get("httpOnly") is not None:
            item["httpOnly"] = bool(c["httpOnly"])
        if c.get("secure") is not None:
            item["secure"] = bool(c["secure"])
        out.append(item)
    return out


def _hub_profile_dir(platform: str, account_id: Any = None) -> Path:
    """采集专用 profile 目录：按「平台 + 账号」隔离，不与后端保活抢锁。

    目录只按平台命名时，不同账号的 Cookie/localStorage 会注入同一份目录，
    多账号连续搜索会复用上一个账号的身份。这里把账号 id 拼进目录名，
    保证一个账号一份目录；指纹/代理在打开时按账号注入。
    """
    segment = normalize_platform(platform)
    if account_id is not None and str(account_id).strip() != "":
        segment = f"{segment}_{account_id}"
    folder = Path(BASE_DIR) / "cookiesFile" / "hub_profiles" / segment
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _open_hub_profile_context(
    playwright, platform: str, cookie_path: Path, *,
    account_id: Any = None, headless: bool = True,
):
    """用「采集专用 persistent profile」打开浏览器。

    账号自己的 profile 会被后端保活长期锁住；但直接退化成一次性 context 又少了
    localStorage，抖音搜索页会回空态。折中做法：给采集一份自己的持久化目录，每次
    打开时把账号的 cookie 和 localStorage 注入进去——既有登录态，又不碰账号目录。
    """
    from account_store import read_storage_state
    from utils.account_browser import account_fingerprint, proxy_settings
    from utils.account_fingerprint import (
        context_options as fingerprint_context_options,
        fingerprint_init_script,
    )

    state = read_storage_state(cookie_path) or {}
    fingerprint = account_fingerprint(cookie_path, account_id=account_id)
    launch_kwargs: dict[str, Any] = {
        "headless": headless,
        "args": [
            "--no-sandbox",
            "--disable-blink-features=AutomationControlled",
            "--lang=zh-CN",
            "--disable-dev-shm-usage",
        ],
        **fingerprint_context_options(fingerprint),
    }
    proxy = proxy_settings(cookie_path)
    if proxy:
        launch_kwargs["proxy"] = proxy
    context = playwright.chromium.launch_persistent_context(
        user_data_dir=str(_hub_profile_dir(platform, account_id)),
        **launch_kwargs,
    )
    try:
        context.add_init_script(script=fingerprint_init_script(fingerprint))
    except Exception:
        pass
    cookies = _normalize_cookies(state.get("cookies"))
    if cookies:
        try:
            context.add_cookies(cookies)
        except Exception:
            for ck in cookies:  # 个别字段不合法时逐条重试，别整批丢
                try:
                    context.add_cookies([ck])
                except Exception:
                    pass
    ls_map: dict[str, dict[str, str]] = {}
    for origin in state.get("origins") or []:
        if not isinstance(origin, dict):
            continue
        name = str(origin.get("origin") or "")
        pairs = {
            str(item.get("name")): str(item.get("value") or "")
            for item in (origin.get("localStorage") or [])
            if isinstance(item, dict) and item.get("name")
        }
        if name and pairs:
            ls_map[name] = pairs
    if ls_map:
        script = (
            "(function(){var m=" + json.dumps(ls_map, ensure_ascii=False) + ";"
            "var s=m[location.origin];if(!s)return;"
            "for(var k in s){try{localStorage.setItem(k,s[k]);}catch(e){}}})();"
        )
        try:
            context.add_init_script(script)
        except Exception:
            pass
    return context


#: 上一次打开浏览器用的是哪条路径（"account-profile" / "hub_profile"），排障用
LAST_OPEN_NOTE = ""


def _open_context(
    playwright,
    platform: str,
    cookie_path: Path,
    *,
    account_id: Any = None,
    headless: bool = True,
    wait_seconds: float = 6.0,
):
    """优先用账号的持久化 profile——指纹、代理、localStorage 都与账号一致。

    后端保活会长期锁住账号 profile（``_ProfileGuard`` 排他），这时 persistent
    launch 直接崩。先短等一下；等不到就用采集专用 profile（见
    ``_open_hub_profile_context``），既不抢锁也不丢 localStorage。
    """
    global LAST_OPEN_NOTE
    from utils.account_browser import open_persistent_account_context_sync

    deadline = time.monotonic() + max(0.0, wait_seconds)
    last_exc: Exception | None = None
    while True:
        try:
            handle = open_persistent_account_context_sync(
                playwright, cookie_path, account_id=account_id, headless=headless
            )
            LAST_OPEN_NOTE = "account-profile"
            return handle
        except Exception as exc:
            last_exc = exc
            if time.monotonic() >= deadline:
                break
            time.sleep(2.0)

    reason = type(last_exc).__name__ if last_exc else "unknown"
    LAST_OPEN_NOTE = f"hub_profile（账号 profile 等 {int(wait_seconds)}s 未释放：{reason}）"
    return _open_hub_profile_context(
        playwright, platform, cookie_path, account_id=account_id, headless=headless
    )


#: 单平台单次采集上限，默认 0 = 不设上限（滚到平台自己说"没有更多了"）。
#: 搜索页是无限滚动，理论上可以一直拉；真要限制就用 FLOWOPS_HUB_MAX_COLLECT 设个数。
MAX_COLLECT = max(0, int(os.environ.get("FLOWOPS_HUB_MAX_COLLECT", "0") or 0))
#: 连续几轮滚动都没有新条目 -> 判定已经到底
IDLE_ROUNDS = 3
#: 最多滚多少轮（纯物理兜底，正常页面滚不到这么多）
MAX_ROUNDS = max(10, int(os.environ.get("FLOWOPS_HUB_MAX_ROUNDS", "400") or 400))
#: 平台自己给出的"到底了"文案
_NO_MORE_TEXT = ("没有更多了", "没有更多", "已经到底", "到底了", "暂无更多", "没更多了")


def _scroll_once(page: Any) -> None:
    """把列表往下推一格：滚轮 + 主文档 + 内部滚动容器三路一起上。

    只滚 ``mouse.wheel`` 在虚拟列表上会漏（抖音搜索结果就是），只 ``scrollTo``
    又推不动内部容器，所以三种都做一遍。
    """
    try:
        page.mouse.move(720, 560)  # 鼠标落在内容区，wheel 才作用在列表上
        page.mouse.wheel(0, 2600)
    except Exception:
        pass
    try:
        page.evaluate(
            """() => {
                const se = document.scrollingElement || document.documentElement;
                window.scrollTo(0, se.scrollHeight);
                const nodes = document.querySelectorAll('div');
                for (let i = 0; i < nodes.length; i += 1) {
                    const el = nodes[i];
                    if (el.clientHeight > 260 && el.scrollHeight - el.clientHeight > 400) {
                        el.scrollTop = el.scrollHeight;
                    }
                }
            }"""
        )
    except Exception:
        pass


def _hit_no_more(page: Any) -> bool:
    """页面底部是否出现"没有更多了"这类文案。"""
    try:
        tail = page.inner_text("body")[-1200:]
    except Exception:
        return False
    return any(key in tail for key in _NO_MORE_TEXT)


def collect_via_browser(
    platform: str,
    keyword: str,
    *,
    limit: int = 0,
    media_types: list[str] | None = None,
    headless: bool = True,
    timeout_ms: int = 25000,
    account: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """打开平台搜索页，一路滚到底，靠拦截响应的方式收数据。

    ``limit=0``（默认）不设人为上限：滚到"没有新条目"或平台提示到底为止，
    最多 ``MAX_COLLECT`` 条。签名由页面自己算，我们只收包。
    """
    platform = normalize_platform(platform)
    probe = BROWSER_PROBES.get(platform)
    if not probe:
        raise ValueError(f"平台 {platform} 没有浏览器采集路径")

    if not account:
        raise RuntimeError(f"{platform} 未指定采集账号，请先在账号管理里选择要用的账号")
    cookie_path = Path(account["cookie_path"])

    want = int(limit or 0)
    if want > 0:
        cap = min(want, MAX_COLLECT) if MAX_COLLECT > 0 else want
    else:
        cap = MAX_COLLECT if MAX_COLLECT > 0 else 10 ** 9

    from playwright.sync_api import sync_playwright  # 延迟导入，CLI 自检不联网

    collected: list[dict[str, Any]] = []
    seen: set[str] = set()

    with sync_playwright() as p:
        # 出口完全交给 account_browser：账号配了代理走账号代理，否则走系统代理。
        # 不要在这里注入 proxy（"direct://" 会被规范化成 http://direct 而直接崩浏览器）。
        handle = _open_context(p, platform, cookie_path, account_id=account.get("id"), headless=headless)
        try:
            page = handle.new_page()
            target = _search_url(platform, keyword, media_types)

            def _on_response(resp) -> None:
                try:
                    if not any(m in resp.url for m in probe["match"]):
                        return
                    if resp.status != 200:
                        return
                    payload = resp.json()
                except Exception:
                    return
                for item in PARSERS[platform](payload, keyword):
                    if item["item_id"] in seen:
                        continue
                    seen.add(item["item_id"])
                    collected.append(item)

            page.on("response", _on_response)
            # 先进首页热一下：走 storage_state 兜底时没有 localStorage，
            # 首页的 JS 会补 ttwid / 各类风控 token，再跳搜索页才拿得到数据
            warm = probe.get("warmup_url")
            if warm:
                try:
                    page.goto(warm, timeout=timeout_ms, wait_until="domcontentloaded")
                    page.wait_for_timeout(2600)
                except Exception:
                    pass
            page.goto(target, timeout=timeout_ms, wait_until="domcontentloaded")
            page.wait_for_timeout(int(probe["wait_ms"]))

            # 一直滚到：连续 3 轮没有新条目 / 平台提示到底 / 触到上限
            idle = 0
            for _ in range(MAX_ROUNDS):
                if len(collected) >= cap:
                    break
                before = len(collected)
                _scroll_once(page)
                page.wait_for_timeout(int(probe.get("scroll_wait_ms", 1800)))
                if len(collected) > before:
                    idle = 0
                    continue
                idle += 1
                if idle >= IDLE_ROUNDS:
                    break
                if len(collected) > 20 and _hit_no_more(page):
                    page.wait_for_timeout(1200)  # 等收尾的请求落地
                    break

            if not collected:
                # 一条都没收到时别静默返回空数组——多半是验证码/掉登录，报出来才查得动
                try:
                    title = page.title()
                except Exception:
                    title = ""
                page.close()
                if any(k in title for k in ("验证码", "验证", "登录", "captcha", "Captcha")):
                    raise RuntimeError(
                        f"{platform} 触发了验证码或登录失效（页面标题：{title}），"
                        "去账号管理里重新登录该平台再试"
                    )
                raise RuntimeError(f"{platform} 没有抓到任何结果（页面标题：{title or '未知'}）")
            page.close()
        finally:
            try:
                handle.close()
            except Exception:
                pass

    return collected[:cap]


def collect_weibo(keyword: str, *, limit: int = 0) -> list[dict[str, Any]]:
    """微博公开搜索接口（需访客 SUB cookie，裸请求会被 432 风控）。

    实测：无登录态直接打 m.weibo.cn/api/container/getIndex 会返回 432，
    要先用访客系统换 SUB/SUBP 再请求；仍拿不到时按"该平台暂不可采"上报。
    """
    import requests

    session = requests.Session()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 "
            "(KHTML, like Gecko) Mobile/15E148"
        ),
        "Referer": f"https://m.weibo.cn/search?containerid=100103type%3D1%26q%3D{quote(keyword)}",
        "MWeibo-Pwa": "1",
        "X-Requested-With": "XMLHttpRequest",
    }
    _weibo_guest(session, headers["User-Agent"])
    resp = session.get(
        "https://m.weibo.cn/api/container/getIndex",
        params={"containerid": f"100103type=1&q={keyword}", "page_type": "searchall"},
        headers=headers,
        timeout=15,
    )
    if resp.status_code != 200 or not resp.text.lstrip().startswith("{"):
        raise RuntimeError(f"微博搜索被风控（HTTP {resp.status_code}），需要挂已登录 cookie")
    items = PARSERS["weibo"](resp.json(), keyword)
    return items[:limit] if limit else items


def _weibo_guest(session: Any, ua: str) -> None:
    """换一份访客 cookie（SUB/SUBP），失败就继续裸请求。"""
    try:
        session.get("https://m.weibo.cn/", headers={"User-Agent": ua}, timeout=12)
    except Exception:
        pass


#: 子进程回传 JSON 的标记行（父进程 stdout 里混着日志，只认这一行）
_MARK = "###HUB_JSON###"


class SearchCancelled(RuntimeError):
    """素材采集被用户取消（异步任务回收用）。"""


def _kill_process_tree(proc) -> None:
    """终止子进程及其整个进程树（含它拉起的浏览器进程）。"""
    import subprocess

    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=15,
            )
            return
    except Exception:
        pass
    try:
        proc.kill()
    except Exception:
        pass


def collect_isolated(
    platform: str,
    keyword: str,
    *,
    limit: int = 0,
    media_types: list[str] | None = None,
    headless: bool = True,
    timeout: int = 900,
    account: dict[str, Any] | None = None,
    cancelled: Any = None,
) -> list[dict[str, Any]]:
    """在一个独立进程里跑采集。

    同进程内连续 launch 两个 persistent context 会撞 profile 的 quota 库
    （``TargetClosedError`` + ``Could not open the quota database``），
    所以多平台采集一律分进程，顺带把"单平台崩溃拖垮整批"也隔开了。
    """
    import subprocess

    cmd = [
        sys.executable, str(Path(__file__).resolve()), "collect",
        "--platform", platform, "--keyword", keyword, "--limit", str(limit), "--json",
    ]
    for m in media_types or []:
        cmd += ["--media-type", str(m)]
    if not headless:
        cmd.append("--headed")
    if account:
        cmd += ["--account-id", str(account.get("id") or "")]
        cmd += ["--cookie-path", str(account.get("cookie_path") or "")]
    child_env = os.environ.copy()
    child_env["PYTHONIOENCODING"] = "utf-8"
    child_env["PYTHONUTF8"] = "1"
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(BASE_DIR),
        env=child_env,
    )
    deadline = time.monotonic() + max(1.0, float(timeout))
    out = err = None
    while True:
        if cancelled is not None and cancelled():
            _kill_process_tree(proc)
            raise SearchCancelled(f"{platform} 采集已被取消")
        if time.monotonic() >= deadline:
            _kill_process_tree(proc)
            try:
                out, err = proc.communicate(timeout=10)
            except Exception:
                out, err = "", ""
            raise RuntimeError(f"{platform} 采集超时（{int(timeout)}s），已终止整个进程树")
        try:
            out, err = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            continue
    for line in reversed((out or "").splitlines()):
        if line.startswith(_MARK):
            payload = json.loads(line[len(_MARK):])
            if payload.get("error"):
                raise RuntimeError(payload["error"])
            return payload.get("items") or []
    tail = (err or out or "").strip().splitlines()[-3:]
    raise RuntimeError(f"采集子进程无有效输出: {' | '.join(tail)[:300]}")


def _media_for(platform: str, media_types: Any) -> list[str] | None:
    """media_types 既可以是全局列表，也可以是 {平台: [格式]} —— 后者才能表达
    「抖音只要视频 + 小红书只要图片」这种分平台筛选。"""
    if isinstance(media_types, dict):
        picked = media_types.get(platform) or media_types.get(normalize_platform(platform)) or []
        if isinstance(picked, str):
            picked = [p for p in picked.split(",") if p]
        wanted = [normalize_media_type(m) for m in picked]
        return wanted or None
    if media_types:
        return [normalize_media_type(m) for m in media_types]
    return None


def search(
    keyword: str,
    *,
    platforms: list[str] | None = None,
    media_types: Any = None,
    limit: int = 0,
    headless: bool = True,
    persist: bool = True,
    isolate: bool = True,
    accounts: dict[str, Any] | None = None,
    progress: Any = None,
    cancelled: Any = None,
) -> dict[str, Any]:
    """统一入口：按平台分发采集 → 过滤格式 → 落库。

    ``limit=0``（默认）不设人为上限：每个平台滚到底，最多 ``MAX_COLLECT`` 条。
    """
    platforms = platforms or [k for k, v in PLATFORM_CAPABILITY.items() if v["supported"]]
    ordered: list[str] = []
    for raw_name in platforms:
        key = normalize_platform(raw_name)
        if key not in ordered:
            ordered.append(key)
    platforms = ordered
    accounts = accounts or {}
    result: dict[str, Any] = {"keyword": keyword, "items": [], "errors": {}, "skipped": {}}
    for idx, platform in enumerate(platforms):
        meta = PLATFORM_CAPABILITY.get(platform)
        if not meta:
            result["errors"][platform] = "未知平台"
            continue
        if not meta["supported"]:
            result["skipped"][platform] = meta["note"]
            continue
        wanted_types = _media_for(platform, media_types)
        public_fallback = platform in PUBLIC_IMAGE_SEARCH_DOMAINS
        native_error: Exception | None = None
        items: list[dict[str, Any]] = []
        used_public_index = False
        account = accounts.get(platform)
        has_login = platform == "weibo" or account is not None
        if progress is not None:
            progress(int(idx / max(1, len(platforms)) * 99), f"正在采集 {platform}")

        if has_login:
            try:
                if platform == "weibo":
                    items = collect_weibo(keyword, limit=limit)
                elif isolate:
                    items = collect_isolated(
                        platform, keyword, limit=limit, media_types=wanted_types,
                        headless=headless, account=account, cancelled=cancelled,
                    )
                else:
                    items = collect_via_browser(
                        platform, keyword, limit=limit, media_types=wanted_types,
                        headless=headless, account=account,
                    )
            except SearchCancelled:
                raise
            except Exception as exc:  # 登录态失效应优先尝试公开索引
                native_error = exc
                if not public_fallback:
                    result["errors"][platform] = f"{type(exc).__name__}: {exc}"
                    continue

        if public_fallback and not items:
            used_public_index = True
            try:
                items = collect_public_image_search(platform, keyword, limit=limit)
            except Exception as exc:
                if native_error is not None:
                    result["errors"][platform] = (
                        f"{type(native_error).__name__}: {native_error}; "
                        f"公开索引: {type(exc).__name__}: {exc}"
                    )
                else:
                    result["skipped"][platform] = (
                        f"未登录公开索引暂不可用：{type(exc).__name__}: {exc}"
                    )
                continue
            if not items and native_error is None:
                result["skipped"][platform] = "未登录，公开索引暂未返回该关键词的图片"
                continue
            if not items and native_error is not None:
                result["errors"][platform] = f"{type(native_error).__name__}: {native_error}"
                continue

        if wanted_types:
            wanted = set(wanted_types)
            items = [i for i in items if i["media_type"] in wanted]
        if used_public_index and not items:
            result["skipped"][platform] = "未登录时公开索引只提供图片；如需视频请登录后搜索"
            continue
        if account and items:
            source_account = str(account.get("name") or account.get("id") or "")
            for item in items:
                item["source_account"] = source_account
        if persist:
            upsert_items(items)
        result["items"].extend(items)
    if progress is not None:
        progress(100, "采集完成")
    result["total"] = len(result["items"])
    return result


# ---------------------------------------------------------------- 下载进素材库
HUB_DOWNLOAD_DIR = Path(BASE_DIR) / "uploadFile" / "hub"

#: 单文件下载字节上限；0 表示不设限。默认 512MB，防止异常直链把磁盘写满。
HUB_MAX_DOWNLOAD_BYTES = max(
    0, int(os.environ.get("FLOWOPS_HUB_MAX_DOWNLOAD_BYTES", "0") or 0)
) or (512 * 1024 * 1024)


def _reject_non_media(path: Path) -> str:
    """检查下载内容是否像 HTML 错误页/文本而不是媒体文件。

    返回非空字符串表示应丢弃；返回空串表示通过。只读文件头做便宜判断，
    不把大文件整个读进内存。
    """
    try:
        with path.open("rb") as fh:
            head = fh.read(64)
    except OSError:
        return "无法读取下载内容"
    stripped = head.lstrip()
    if not stripped:
        return "下载内容为空"
    if stripped.lower().startswith((b"<!doctype", b"<html", b"<?xml", b"<script")):
        return "响应是 HTML 而不是媒体文件"
    return ""


_EXT_BY_CT = {
    "video/mp4": ".mp4",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
}

def _safe_name(text: str, fallback: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\s#]+', "_", (text or "").strip())[:40]
    return name.strip("_") or fallback


def download_item(
    platform: str,
    item_id: str,
    *,
    tags: str = "",
    uploaded_by: str = "hub",
) -> dict[str, Any]:
    """把搜索命中项下载到 uploadFile/hub/ 并写入 file_records。

    这一步才是闭环：搜到的素材直接出现在「素材管理」里，可以被发布链路选中。
    """
    import requests

    import material_ops

    with connect(DB, timeout=30) as c:
        row = c.execute(
            "SELECT * FROM hub_items WHERE platform=? AND item_id=?", (platform, str(item_id))
        ).fetchone()
    if not row:
        raise LookupError(f"hub_items 里没有 {platform}/{item_id}，先搜索一次")
    row = dict(row)
    if row.get("local_path") and Path(row["local_path"]).exists():
        return {"ok": True, "skipped": True, "local_path": row["local_path"],
                "material_id": row.get("material_id") or 0}

    media_url = row.get("media_url") or row.get("cover_url") or ""
    if not media_url:
        raise ValueError("该条没有可下载的 media_url（平台未回传直链）")

    session = requests.Session()
    with session.get(
        media_url,
        headers={"User-Agent": _UA, "Referer": row.get("page_url") or media_url},
        stream=True,
        timeout=90,
    ) as resp:
        resp.raise_for_status()
        content_length = str(resp.headers.get("content-length") or "")
        if content_length.isdigit() and int(content_length) > HUB_MAX_DOWNLOAD_BYTES:
            raise ValueError(f"下载文件超过大小上限（{HUB_MAX_DOWNLOAD_BYTES} 字节）")
        ct = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        ext = _EXT_BY_CT.get(ct)
        if not ext:
            guess = Path(media_url.split("?")[0]).suffix.lower()
            ext = guess if guess in (".mp4", ".jpg", ".jpeg", ".png", ".webp", ".heic") else (
                ".mp4" if row.get("media_type") == MEDIA_VIDEO else ".jpg"
            )

        out_dir = HUB_DOWNLOAD_DIR / platform
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = _safe_name(row.get("title"), f"{platform}_{item_id}")
        path = out_dir / f"{stem}_{item_id[-8:]}{ext}"
        part_path = out_dir / f".{path.name}.part"
        size = 0
        try:
            with open(part_path, "wb") as fh:
                for chunk in resp.iter_content(1024 * 256):
                    if chunk:
                        size += len(chunk)
                        if size > HUB_MAX_DOWNLOAD_BYTES:
                            raise ValueError(f"下载文件超过大小上限（{HUB_MAX_DOWNLOAD_BYTES} 字节）")
                        fh.write(chunk)
            if size == 0:
                raise ValueError("下载内容为空")
            reject = _reject_non_media(part_path)
            if reject:
                raise ValueError(reject)
            os.replace(part_path, path)
        except Exception:
            try:
                part_path.unlink()
            except OSError:
                pass
            raise
    md5 = material_ops.file_md5(path)
    tag_text = ",".join(t for t in (tags, "hub", platform, row.get("keyword") or "") if t)
    material_id = material_ops.record_upload(
        filename=path.name,
        filesize=size / 1024 / 1024,
        file_path=str(path),
        md5=md5,
        tags=tag_text,
        uploaded_by=uploaded_by,
    )
    with connect(DB, timeout=30) as c:
        c.execute(
            "UPDATE hub_items SET local_path=?, material_id=? WHERE platform=? AND item_id=?",
            (str(path), material_id, platform, str(item_id)),
        )
    return {
        "ok": True,
        "skipped": False,
        "local_path": str(path),
        "material_id": material_id,
        "bytes": size,
    }


# ------------------------------------------------------------------ Flask 挂载
def register(app) -> None:
    from flask import jsonify, request
    import task_jobs

    @task_jobs.runner("hub.search")
    def _run_hub_search(params, progress, cancelled):
        try:
            return search(
                params.get("keyword", ""),
                platforms=params.get("platforms"),
                media_types=params.get("media_types"),
                limit=int(params.get("limit") or 0),
                headless=bool(params.get("headless", True)),
                accounts=params.get("accounts") or {},
                progress=progress,
                cancelled=cancelled,
            )
        except SearchCancelled as exc:
            raise task_jobs.TaskCancelled() from exc

    @app.route("/hub/platforms", methods=["GET"])
    def hub_platforms():
        """平台能力 + 当前是否真有可用账号（没登录的平台搜了也是空，提前告诉前端）。"""
        data: dict[str, Any] = {}
        for key, meta in PLATFORM_CAPABILITY.items():
            item = dict(meta)
            item["has_account"] = _any_account_in_scope(key)
            data[key] = item
        return jsonify({"code": 200, "data": data, "msg": None})

    @app.route("/hub/search", methods=["POST"])
    def hub_search():
        data = request.get_json(force=True) or {}
        keyword = str(data.get("keyword") or "").strip()
        if not keyword:
            return jsonify({"code": 400, "msg": "keyword required"}), 400
        platforms = data.get("platforms") or None
        media_types = data.get("mediaTypes") or data.get("media_types") or None
        if isinstance(platforms, str):
            platforms = [p for p in platforms.split(",") if p]
        if isinstance(media_types, str):
            media_types = [m for m in media_types.split(",") if m]
        if not platforms and isinstance(media_types, dict):
            platforms = list(media_types.keys())
        platforms = [normalize_platform(p) for p in (platforms or [])]

        raw_accounts = data.get("accounts") or data.get("accountMap") or {}
        if isinstance(raw_accounts, (int, str)):
            raw_accounts = {platforms[0]: raw_accounts} if platforms else {}
        accounts: dict[str, Any] = {}
        for platform in platforms:
            meta = PLATFORM_CAPABILITY.get(platform)
            if not meta or not meta.get("need_login"):
                continue
            account = resolve_account(platform, raw_accounts.get(platform))
            if account is None and platform not in PUBLIC_IMAGE_SEARCH_DOMAINS:
                return jsonify({
                    "code": 400,
                    "msg": f"{platform} 需要指定一个可用账号（未登录且无公开索引兜底）",
                }), 400
            if account is not None:
                accounts[platform] = account

        try:
            task = task_jobs.submit("hub.search", {
                "keyword": keyword,
                "platforms": platforms,
                "media_types": media_types,
                "limit": int(data.get("limit") or 0),
                "headless": bool(data.get("headless", True)),
                "accounts": accounts,
            })
        except Exception as exc:
            return jsonify({"code": 500, "msg": f"{type(exc).__name__}: {exc}"}), 500
        return jsonify({"code": 200, "data": {"taskId": task["id"]}, "msg": None})

    @app.route("/hub/items", methods=["GET"])
    def hub_items():
        platforms = [p for p in (request.args.get("platforms") or "").split(",") if p]
        media_types = [m for m in (request.args.get("mediaTypes") or "").split(",") if m]
        keyword = request.args.get("keyword", "")
        rows = query_items(
            keyword=keyword,
            platforms=platforms or None,
            media_types=media_types or None,
            limit=int(request.args.get("limit", 50)),
            offset=int(request.args.get("offset", 0)),
        )
        total = count_items(
            keyword=keyword,
            platforms=platforms or None,
            media_types=media_types or None,
        )
        return jsonify({"code": 200, "data": rows, "total": total, "msg": None})

    @app.route("/hub/download", methods=["POST"])
    def hub_download():
        """选中条目 → 下载到 uploadFile/hub/ → 进 file_records，可直接拿去发布。"""
        data = request.get_json(force=True) or {}
        platform = str(data.get("platform") or "")
        ids = data.get("itemIds") or data.get("item_ids") or []
        if isinstance(ids, str):
            ids = [x for x in ids.split(",") if x]
        if not platform or not ids:
            return jsonify({"code": 400, "msg": "platform and itemIds required"}), 400
        done, failed = [], []
        for item_id in ids:
            try:
                done.append(download_item(platform, str(item_id), uploaded_by="hub"))
            except Exception as exc:
                failed.append({"item_id": str(item_id), "error": f"{type(exc).__name__}: {exc}"})
        return jsonify({"code": 200, "data": {"done": done, "failed": failed}, "msg": None})


init_db()


# ------------------------------------------------------------------------ CLI
def _selftest() -> int:
    """离线自检：不联网，只验解析器 + 落库 + 筛选。"""
    failures: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        if not cond:
            failures.append(f"{name} {detail}".strip())
        print(f"[{'ok' if cond else 'FAIL'}] {name} {detail}")

    dy = parse_douyin(
        {
            "data": [
                {
                    "aweme_info": {
                        "aweme_id": "7412345678901234567",
                        "desc": "漓江日出 竹筏",
                        "create_time": 1720000000,
                        "author": {"nickname": "桂林小航", "sec_uid": "MS4wLjABAAAA"},
                        "video": {"duration": 15000,
                                  "cover": {"url_list": ["https://cdn/dy_cover.jpg"]},
                                  "play_addr": {"url_list": ["https://cdn/dy_play.mp4"]}},
                        "statistics": {"digg_count": 3120, "comment_count": 88},
                        "images": None,
                    }
                },
                {
                    "aweme_info": {
                        "aweme_id": "7412345678901234568",
                        "desc": "漓江九马画山图集",
                        "author": {"nickname": "阳朔老张", "sec_uid": "MS4wLjABBBBB"},
                        "images": [{"url_list": ["https://cdn/dy_img1.jpg"]}],
                        "statistics": {"digg_count": 999, "comment_count": 7},
                    }
                },
            ]
        },
        "漓江",
    )
    check("douyin 条数", len(dy) == 2, f"got={len(dy)}")
    check("douyin 视频类型", dy[0]["media_type"] == MEDIA_VIDEO, dy[0]["media_type"])
    check("douyin 图集类型", dy[1]["media_type"] == MEDIA_IMAGE, dy[1]["media_type"])
    check("douyin 封面", dy[0]["cover_url"] == "https://cdn/dy_cover.jpg", dy[0]["cover_url"])
    check("douyin 播放直链", dy[0]["media_url"] == "https://cdn/dy_play.mp4", dy[0]["media_url"])
    check("douyin 时间", dy[0]["publish_time"].startswith("2024-07-03"), dy[0]["publish_time"])

    xhs = parse_xiaohongshu(
        {
            "data": {
                "items": [
                    {
                        "id": "66aabbcc000000001e00abcd",
                        "note_card": {
                            "type": "normal",
                            "display_title": "漓江竹筏拍照机位",
                            "user": {"nickname": "阳朔旅拍", "user_id": "5f0001"},
                            "cover": {"url_default": "https://sns/xhs1.jpg"},
                            "interact_info": {"liked_count": "1.2万", "comment_count": "34"},
                        },
                    },
                    {
                        "id": "66aabbcc000000001e00abce",
                        "note_card": {
                            "type": "video",
                            "display_title": "漓江航拍",
                            "user": {"nickname": "航拍阿凯", "user_id": "5f0002"},
                            "cover": {"url_default": "https://sns/xhs2.jpg"},
                            "video": {"media": {"stream": {"h264": [
                                {"master_url": "https://sns/xhs2.mp4"}]}}},
                            "interact_info": {"liked_count": "876"},
                        },
                    },
                ]
            }
        },
        "漓江",
    )
    check("xhs 条数", len(xhs) == 2, f"got={len(xhs)}")
    check("xhs 图片类型", xhs[0]["media_type"] == MEDIA_IMAGE, xhs[0]["media_type"])
    check("xhs 视频类型", xhs[1]["media_type"] == MEDIA_VIDEO, xhs[1]["media_type"])
    check("xhs 万单位", xhs[0]["like_count"] == 12000, str(xhs[0]["like_count"]))
    check("xhs 视频直链", xhs[1]["media_url"] == "https://sns/xhs2.mp4", xhs[1]["media_url"])

    wb = parse_weibo(
        {
            "data": {
                "cards": [
                    {
                        "card_group": [
                            {
                                "mblog": {
                                    "id": "5012345678",
                                    "text": "<a href='#'>#漓江#</a> 今日水位",
                                    "created_at": "Mon Jul 01 10:00:00 +0800 2024",
                                    "attitudes_count": 12,
                                    "comments_count": 3,
                                    "user": {"screen_name": "桂林发布", "id": 123},
                                    "pics": [{"url": "https://wx/wb1.jpg"}],
                                }
                            }
                        ]
                    }
                ]
            }
        },
        "漓江",
    )
    check("weibo 条数", len(wb) == 1, f"got={len(wb)}")
    check("weibo 去标签", "#漓江#" in wb[0]["title"] and "<a" not in wb[0]["title"], wb[0]["title"])
    check("weibo 时间", wb[0]["publish_time"].startswith("2024-07-01"), wb[0]["publish_time"])

    ks = parse_kuaishou(
        {"data": {"feeds": [{"photo": {"id": "3xabc", "caption": "漓江边", "duration": 9000,
                                      "coverUrl": "https://ks/ks1.jpg", "realLikeCount": 55,
                                      "timestamp": 1720000000000},
                             "author": {"name": "老表", "id": 9}}]}},
        "漓江",
    )
    check("kuaishou 条数", len(ks) == 1, f"got={len(ks)}")

    public_dy = parse_public_image_search(
        {
            "list": [
                {
                    "title": "漓江日落 📍桂林",
                    "site": "www.douyin.com",
                    "link": "http://www.douyin.com/note/7412345678901234567",
                    "thumb": "https://p0.ssl.qhimgs1.com/dy.jpg",
                },
                {
                    "title": "不属于该平台",
                    "site": "example.com",
                    "link": "https://example.com/post/1",
                    "thumb": "https://example.com/1.jpg",
                },
            ]
        },
        "douyin",
        "漓江",
    )
    check("公开索引 抖音条数", len(public_dy) == 1, f"got={len(public_dy)}")
    public_title = public_dy[0]["title"] if public_dy else ""
    check("公开索引 图片资源", bool(public_dy) and public_dy[0]["media_type"] == MEDIA_IMAGE)
    check("公开索引 emoji 标题", "📍" in public_title, public_title)
    check("公开索引 HTTPS", bool(public_dy) and public_dy[0]["page_url"].startswith("https://"))

    # 落库去重 + 筛选
    total = dy + xhs + wb + ks
    for it in total:
        it["keyword"] = "漓江_selftest"
    upsert_items(total)
    upsert_items(total)  # 二次写入不应重复
    only_dy_video = query_items(
        keyword="漓江_selftest", platforms=["douyin"], media_types=[MEDIA_VIDEO], limit=50
    )
    check(
        "筛选 抖音+视频",
        len(only_dy_video) == 1 and only_dy_video[0]["item_id"] == "7412345678901234567",
        f"got={len(only_dy_video)}",
    )
    only_xhs_img = query_items(
        keyword="漓江_selftest", platforms=["xiaohongshu"], media_types=[MEDIA_IMAGE], limit=50
    )
    check("筛选 小红书+图片", len(only_xhs_img) == 1, f"got={len(only_xhs_img)}")
    all_rows = query_items(keyword="漓江_selftest", limit=50)
    check("去重后总数", len(all_rows) == len(total) == 6, f"got={len(all_rows)}")

    # 不支持的平台不编造数据
    res = search("漓江", platforms=["tencent"], limit=1, persist=False)
    check("视频号返 skipped 而非假数据", res["total"] == 0 and "tencent" in res["skipped"],
          str(res["skipped"]))
    check("视频号能力标 unsupported", PLATFORM_CAPABILITY["tencent"]["supported"] is False)
    check("别名 channels→tencent", normalize_platform("channels") == "tencent")

    # 分平台筛选：抖音只要视频、小红书只要图片
    check("分平台筛选 抖音", _media_for("douyin", {"douyin": ["video"], "xiaohongshu": ["image"]}) == ["video"])
    check("分平台筛选 小红书",
          _media_for("xiaohongshu", {"douyin": ["video"], "xiaohongshu": ["image"]}) == ["image"])
    check("分平台筛选 未指定平台兜底", _media_for("weibo", {"douyin": ["video"]}) is None)
    check("中文格式别名", normalize_media_type("图片") == MEDIA_IMAGE and
          normalize_media_type("视频") == MEDIA_VIDEO)

    # 下载未知条目应报明确错误
    try:
        download_item("douyin", "not-exist-id")
        check("下载未知条目报错", False, "没抛异常")
    except LookupError:
        check("下载未知条目报错", True)

    # 清理自检数据
    with connect(DB, timeout=30) as c:
        c.execute("DELETE FROM hub_items WHERE keyword='漓江_selftest'")

    print("\n=== selftest", "PASS" if not failures else f"FAIL ({len(failures)})", "===")
    for f in failures:
        print(" -", f)
    return 0 if not failures else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="素材搜索中台")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("selftest", help="离线解析自检")

    sp = sub.add_parser("search", help="按关键词采集")
    sp.add_argument("--keyword", required=True)
    sp.add_argument("--platform", action="append", default=None,
                    help="可多次指定：douyin/xiaohongshu/weibo/kuaishou")
    sp.add_argument("--media-type", action="append", default=None,
                    help="可多次指定：video/image")
    sp.add_argument("--limit", type=int, default=0, help="0 = 不设上限，滚到底")
    sp.add_argument("--headed", action="store_true", help="显示浏览器窗口（首次调试用）")
    sp.add_argument("--json", action="store_true", help="输出 JSON")
    sp.add_argument("--account-id", default=None, help="采集账号 id（登录型平台需要；缺省不自动挑选）")

    cp = sub.add_parser("collect", help="单平台采集（内部用，独立进程）")
    cp.add_argument("--platform", required=True)
    cp.add_argument("--keyword", required=True)
    cp.add_argument("--media-type", action="append", default=None)
    cp.add_argument("--limit", type=int, default=0, help="0 = 不设上限，滚到底")
    cp.add_argument("--headed", action="store_true")
    cp.add_argument("--json", action="store_true")
    cp.add_argument("--account-id", default=None, help="采集账号 id")
    cp.add_argument("--cookie-path", default=None, help="采集账号凭据路径（内部用）")

    args = parser.parse_args(argv)
    if args.cmd == "selftest":
        return _selftest()

    if args.cmd == "collect":
        try:
            account = None
            if args.account_id or args.cookie_path:
                account = {
                    "id": int(args.account_id or 0),
                    "cookie_path": args.cookie_path or "",
                }
            items = collect_via_browser(
                args.platform,
                args.keyword,
                limit=args.limit,
                media_types=args.media_type,
                headless=not args.headed,
                account=account,
            )
            print(_MARK + json.dumps(
                {"items": items, "error": "", "note": LAST_OPEN_NOTE}, ensure_ascii=True))
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            if LAST_OPEN_NOTE:
                detail += f" [浏览器路径={LAST_OPEN_NOTE[:110]}]"
            print(_MARK + json.dumps({"items": [], "error": detail}, ensure_ascii=True))
            return 1
        return 0

    accounts: dict[str, Any] = {}
    if getattr(args, "account_id", None):
        for platform in (args.platform or []):
            key = normalize_platform(platform)
            acc = resolve_account(key, args.account_id)
            if acc is not None:
                accounts[key] = acc
    res = search(
        args.keyword,
        platforms=args.platform,
        media_types=args.media_type,
        limit=args.limit,
        headless=not args.headed,
        accounts=accounts,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"关键词 {res['keyword']} 共 {res['total']} 条")
        for it in res["items"]:
            print(f"  [{it['platform']}/{it['media_type']}] {it['title'][:40]}  👍{it['like_count']}")
        for p, err in res["errors"].items():
            print(f"  ! {p}: {err}")
        for p, why in res["skipped"].items():
            print(f"  - {p}: {why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
