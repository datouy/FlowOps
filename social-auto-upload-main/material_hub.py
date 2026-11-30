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

import conf_bootstrap  # noqa: F401 - 首次运行自动从 conf.example.py 生成 conf.py

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from conf import BASE_DIR
from db_utils import connect

DB = Path(BASE_DIR) / "db" / "database.db"
COOKIE_DIR = Path(BASE_DIR) / "cookies"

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
        "media_types": (MEDIA_VIDEO, MEDIA_IMAGE),
        "note": "综合搜索页 + XHR 拦截；图集归为 image",
    },
    "xiaohongshu": {
        "name": "小红书",
        "supported": True,
        "need_login": True,
        "media_types": (MEDIA_IMAGE, MEDIA_VIDEO),
        "note": "search_result 页 + /api/sns/web/v1/search/notes 拦截",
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
        "media_types": (MEDIA_VIDEO, MEDIA_IMAGE),
        "note": "搜索页 XHR 拦截；签名由页面自带",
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


def query_items(
    *,
    keyword: str = "",
    platforms: list[str] | None = None,
    media_types: list[str] | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """按关键词 / 平台 / 格式筛选。前端筛选栏直接落这三个参数。"""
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
    sql = "SELECT * FROM hub_items"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY like_count DESC, id DESC LIMIT ? OFFSET ?"
    args += [max(1, min(int(limit), 200)), max(0, int(offset))]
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
    },
    "kuaishou": {
        "url": {
            "both": "https://www.kuaishou.com/search/video?searchKey={kw}",
            "video": "https://www.kuaishou.com/search/video?searchKey={kw}",
            "image": "https://www.kuaishou.com/search/video?searchKey={kw}",
        },
        "match": ("/rest/wd/photo/search", "/graphql"),
        "wait_ms": 4500,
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
def _cookie_for(platform: str) -> Path | None:
    """从账号表里挑一个该平台已登录账号的 storage_state。

    真实凭据落在 ``cookiesFile/<32hex>.json|.enc``（见 ``account_store``），
    ``cookies/`` 只是历史目录，两个都看一遍。
    """
    platform = normalize_platform(platform)
    try:
        from account_store import credential_file, get_store, platform_type_of

        store = get_store()
        for acc in store.list(platform_type_of(platform)):
            name = str((acc.get("cookie") or {}).get("name") or "")
            if not name:
                continue
            path = credential_file(store.cookies_dir, name)
            if path and path.is_file():
                return path
    except Exception:
        pass
    # 兜底：扫目录按平台名猜
    for base in (Path(BASE_DIR) / "cookiesFile", COOKIE_DIR):
        if not base.is_dir():
            continue
        for path in sorted(base.glob("*.json")) + sorted(base.glob("*.enc")):
            if platform in path.name.lower():
                return path
    return None


class _FallbackHandle:
    """独立 context 的句柄，接口与 account_browser 的 handle 对齐（new_page / close）。"""

    def __init__(self, browser: Any, context: Any):
        self._browser = browser
        self._context = context

    def new_page(self):
        return self._context.new_page()

    def close(self) -> None:
        for closer in (self._context.close, self._browser.close):
            try:
                closer()
            except Exception:
                pass


#: 上一次打开浏览器用的是哪条路径（"account-profile" / "storage_state"），排障用
LAST_OPEN_NOTE = ""


def _open_context(playwright, cookie_path: Path, *, headless: bool = True):
    """优先用账号的持久化 profile —— 指纹、代理都与账号一致。

    但后端的保活/巡检会长期占着同一个 profile 目录（``_ProfileGuard`` 是排他的），
    这时 persistent launch 会直接崩（``TargetClosedError`` + ``Could not open the
    quota database``）。采集只是只读动作，退化成独立 context + storage_state 更划算：
    不碰 profile 目录，也就绝不和后端抢锁。
    """
    global LAST_OPEN_NOTE
    from utils.account_browser import open_persistent_account_context_sync

    try:
        handle = open_persistent_account_context_sync(playwright, cookie_path, headless=headless)
        LAST_OPEN_NOTE = "account-profile"
        return handle
    except Exception as exc:
        first_line = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        LAST_OPEN_NOTE = f"storage_state（profile 被占用：{first_line[:120]}）"

    from account_store import read_storage_state

    state = read_storage_state(cookie_path) or {}
    browser = playwright.chromium.launch(
        headless=headless,
        args=[
            "--no-sandbox",
            "--disable-blink-features=AutomationControlled",
            "--lang=zh-CN",
            "--disable-dev-shm-usage",
        ],
    )
    context = browser.new_context(
        storage_state=state,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        viewport={"width": 1366, "height": 900},
        user_agent=_UA,
    )
    return _FallbackHandle(browser, context)


def collect_via_browser(
    platform: str,
    keyword: str,
    *,
    limit: int = 20,
    media_types: list[str] | None = None,
    headless: bool = True,
    timeout_ms: int = 25000,
) -> list[dict[str, Any]]:
    """打开平台搜索页，拦截响应并解析。签名由页面自己算，我们只收包。"""
    platform = normalize_platform(platform)
    probe = BROWSER_PROBES.get(platform)
    if not probe:
        raise ValueError(f"平台 {platform} 没有浏览器采集路径")

    cookie_path = _cookie_for(platform)
    if cookie_path is None:
        raise RuntimeError(f"{platform} 缺少已登录 cookie，先在账号管理里扫码登录一次")

    from playwright.sync_api import sync_playwright  # 延迟导入，CLI 自检不联网

    collected: list[dict[str, Any]] = []
    seen: set[str] = set()

    with sync_playwright() as p:
        # 出口完全交给 account_browser：账号配了代理走账号代理，否则走系统代理。
        # 不要在这里注入 proxy（"direct://" 会被规范化成 http://direct 而直接崩浏览器）。
        handle = _open_context(p, cookie_path, headless=headless)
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
            page.goto(target, timeout=timeout_ms, wait_until="domcontentloaded")
            page.wait_for_timeout(int(probe["wait_ms"]))
            # 触底加载更多
            for _ in range(2):
                if len(collected) >= limit:
                    break
                page.mouse.wheel(0, 2400)
                page.wait_for_timeout(1600)
            page.close()
        finally:
            try:
                handle.close()
            except Exception:
                pass

    return collected[:limit]


def collect_weibo(keyword: str, *, limit: int = 20) -> list[dict[str, Any]]:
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
    return PARSERS["weibo"](resp.json(), keyword)[:limit]


def _weibo_guest(session: Any, ua: str) -> None:
    """换一份访客 cookie（SUB/SUBP），失败就继续裸请求。"""
    try:
        session.get("https://m.weibo.cn/", headers={"User-Agent": ua}, timeout=12)
    except Exception:
        pass


#: 子进程回传 JSON 的标记行（父进程 stdout 里混着日志，只认这一行）
_MARK = "###HUB_JSON###"


def collect_isolated(
    platform: str,
    keyword: str,
    *,
    limit: int = 20,
    media_types: list[str] | None = None,
    headless: bool = True,
    timeout: int = 180,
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
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=str(BASE_DIR),
    )
    for line in reversed((proc.stdout or "").splitlines()):
        if line.startswith(_MARK):
            payload = json.loads(line[len(_MARK):])
            if payload.get("error"):
                raise RuntimeError(payload["error"])
            return payload.get("items") or []
    tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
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
    limit: int = 20,
    headless: bool = True,
    persist: bool = True,
    isolate: bool = True,
) -> dict[str, Any]:
    """统一入口：按平台分发采集 → 过滤格式 → 落库。"""
    platforms = platforms or [k for k, v in PLATFORM_CAPABILITY.items() if v["supported"]]
    ordered: list[str] = []
    for raw_name in platforms:
        key = normalize_platform(raw_name)
        if key not in ordered:
            ordered.append(key)
    platforms = ordered
    result: dict[str, Any] = {"keyword": keyword, "items": [], "errors": {}, "skipped": {}}
    for platform in platforms:
        cap = PLATFORM_CAPABILITY.get(platform)
        if not cap:
            result["errors"][platform] = "未知平台"
            continue
        if not cap["supported"]:
            result["skipped"][platform] = cap["note"]
            continue
        wanted_types = _media_for(platform, media_types)
        try:
            if platform == "weibo":
                items = collect_weibo(keyword, limit=limit)
            elif isolate:
                items = collect_isolated(
                    platform, keyword, limit=limit, media_types=wanted_types, headless=headless
                )
            else:
                items = collect_via_browser(
                    platform, keyword, limit=limit, media_types=wanted_types, headless=headless
                )
        except Exception as exc:  # 单平台失败不影响整体
            result["errors"][platform] = f"{type(exc).__name__}: {exc}"
            continue
        if wanted_types:
            wanted = set(wanted_types)
            items = [i for i in items if i["media_type"] in wanted]
        if persist:
            upsert_items(items)
        result["items"].extend(items)
    result["total"] = len(result["items"])
    return result


# ---------------------------------------------------------------- 下载进素材库
HUB_DOWNLOAD_DIR = Path(BASE_DIR) / "uploadFile" / "hub"

_EXT_BY_CT = {
    "video/mp4": ".mp4",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
}

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
)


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
    resp = session.get(
        media_url,
        headers={"User-Agent": _UA, "Referer": row.get("page_url") or media_url},
        stream=True,
        timeout=90,
    )
    resp.raise_for_status()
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
    size = 0
    with open(path, "wb") as fh:
        for chunk in resp.iter_content(1024 * 256):
            if chunk:
                fh.write(chunk)
                size += len(chunk)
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

    @app.route("/hub/platforms", methods=["GET"])
    def hub_platforms():
        return jsonify({"code": 200, "data": PLATFORM_CAPABILITY, "msg": None})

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
            # 只给了 {平台: [格式]} 时，平台从它的 key 推出来
            platforms = list(media_types.keys())
        try:
            res = search(
                keyword,
                platforms=platforms,
                media_types=media_types,
                limit=int(data.get("limit") or 20),
                headless=bool(data.get("headless", True)),
            )
        except Exception as exc:
            return jsonify({"code": 500, "msg": f"{type(exc).__name__}: {exc}"}), 500
        return jsonify({"code": 200, "data": res, "msg": None})

    @app.route("/hub/items", methods=["GET"])
    def hub_items():
        platforms = [p for p in (request.args.get("platforms") or "").split(",") if p]
        media_types = [m for m in (request.args.get("mediaTypes") or "").split(",") if m]
        rows = query_items(
            keyword=request.args.get("keyword", ""),
            platforms=platforms or None,
            media_types=media_types or None,
            limit=int(request.args.get("limit", 50)),
            offset=int(request.args.get("offset", 0)),
        )
        return jsonify({"code": 200, "data": rows, "total": len(rows), "msg": None})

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
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--headed", action="store_true", help="显示浏览器窗口（首次调试用）")
    sp.add_argument("--json", action="store_true", help="输出 JSON")

    cp = sub.add_parser("collect", help="单平台采集（内部用，独立进程）")
    cp.add_argument("--platform", required=True)
    cp.add_argument("--keyword", required=True)
    cp.add_argument("--media-type", action="append", default=None)
    cp.add_argument("--limit", type=int, default=20)
    cp.add_argument("--headed", action="store_true")
    cp.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.cmd == "selftest":
        return _selftest()

    if args.cmd == "collect":
        try:
            items = collect_via_browser(
                args.platform,
                args.keyword,
                limit=args.limit,
                media_types=args.media_type,
                headless=not args.headed,
            )
            print(_MARK + json.dumps({"items": items, "error": ""}, ensure_ascii=False))
        except Exception as exc:
            print(_MARK + json.dumps({"items": [], "error": f"{type(exc).__name__}: {exc}"},
                                     ensure_ascii=False))
            return 1
        return 0

    res = search(
        args.keyword,
        platforms=args.platform,
        media_types=args.media_type,
        limit=args.limit,
        headless=not args.headed,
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
