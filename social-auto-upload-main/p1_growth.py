# -*- coding: utf-8 -*-
"""P1 growth features: knowledge base, topic library, campaign workbench, and
action recommendations. All four only add the tables/columns they need.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from flask import Blueprint, jsonify, request

import access_scope
import runtime_config
from conf import BASE_DIR
from db_utils import connect
from utils.log import logger

bp = Blueprint("p1_growth", __name__)

DB = BASE_DIR / "db" / "database.db"

KNOWLEDGE_KINDS = ("doc", "faq", "tone", "script", "taboo")
KNOWLEDGE_KIND_LABELS = {
    "doc": "产品资料", "faq": "常见问题", "tone": "品牌语气",
    "script": "标准话术", "taboo": "禁用表达",
}
TOPIC_STAGES = ("inspiration", "topic", "script", "draft", "review", "published")
TOPIC_STAGE_LABELS = {
    "inspiration": "灵感", "topic": "选题", "script": "脚本",
    "draft": "草稿", "review": "审核", "published": "已发布",
}
PLATFORM_NAMES = {
    1: "小红书", 2: "视频号", 3: "抖音", 4: "快手",
    5: "微博", 6: "百家号", 7: "虎扑", 8: "YouTube",
    9: "TikTok", 10: "支付宝生活号",
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _conn():
    return connect(DB, timeout=15)


def _actor() -> dict:
    identity = access_scope.current_identity() or {}
    return {
        "user_id": int(identity.get("user_id") or 0),
        "username": str(identity.get("user") or "local-admin"),
        "name": str(identity.get("display_name") or identity.get("user") or "local-admin"),
    }


def _json_load(value: Any, fallback: Any) -> Any:
    if value is None:
        return fallback
    if isinstance(value, (list, dict)):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, ValueError):
        return fallback


def _norm_tags(value: Any) -> list[str]:
    data = _json_load(value, [])
    if not isinstance(data, list):
        return []
    return [str(item).strip() for item in data if str(item).strip()][:30]


def _table_exists(conn, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def _add_column(conn, table: str, name: str, ddl: str) -> None:
    cols = {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if name not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def ensure_schema() -> None:
    with _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS knowledge_entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL DEFAULT 'doc',
            title TEXT NOT NULL,
            content TEXT DEFAULT '',
            tags TEXT DEFAULT '[]',
            enabled INTEGER DEFAULT 1,
            created_by TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS topics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            series TEXT DEFAULT '',
            stage TEXT DEFAULT 'topic',
            script TEXT DEFAULT '',
            note TEXT DEFAULT '',
            source_content_id INTEGER,
            priority INTEGER DEFAULT 0,
            created_by TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""")
        c.execute("""CREATE TABLE IF NOT EXISTS campaign_contents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            campaign_id INTEGER NOT NULL,
            content_id INTEGER NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(campaign_id, content_id)
        )""")
        if not _table_exists(c, "campaigns"):
            c.execute("""CREATE TABLE campaigns (
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                content_id INTEGER, budget REAL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )""")
        for name, ddl in (
            ("goal", "TEXT DEFAULT ''"),
            ("main_link", "TEXT DEFAULT ''"),
            ("status", "TEXT DEFAULT 'active'"),
            ("review", "TEXT DEFAULT ''"),
            ("start_at", "TEXT DEFAULT ''"),
            ("end_at", "TEXT DEFAULT ''"),
            ("updated_at", "DATETIME"),
        ):
            _add_column(c, "campaigns", name, ddl)


def _knowledge_context_entries(conn) -> list[dict]:
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM knowledge_entries WHERE enabled=1 ORDER BY kind, id"
    ).fetchall()]
    for row in rows:
        row["tags"] = _norm_tags(row.get("tags"))
        row["kindLabel"] = KNOWLEDGE_KIND_LABELS.get(row.get("kind"), row.get("kind"))
    return rows


def knowledge_context_text() -> str:
    """Enabled knowledge entries joined into an AI prompt context string."""
    try:
        ensure_schema()
        with _conn() as c:
            entries = _knowledge_context_entries(c)
    except Exception as exc:
        logger.warning("read knowledge base failed: {}", exc)
        return ""
    if not entries:
        return ""
    lines = ["【品牌知识库（严格遵守，未知信息不要编造）】"]
    for item in entries:
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        lines.append(f"- {item['kindLabel']}「{item.get('title') or ''}」：{content}")
    return "\n".join(lines)


# ----------------------------------------------------------------------
# 品牌知识库 API
# ----------------------------------------------------------------------

@bp.get("/api/v2/knowledge")
def knowledge_list():
    denied = access_scope.require_any_permission(
        runtime_config.PERM_CONTENT_EDIT, runtime_config.PERM_MESSAGE_OPERATE
    )
    if denied is not None:
        return denied
    ensure_schema()
    kind = str(request.args.get("kind") or "").strip()
    q = str(request.args.get("q") or "").strip()
    with _conn() as c:
        sql = "SELECT * FROM knowledge_entries WHERE 1=1"
        args = []
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        if q:
            like = f"%{q}%"
            sql += " AND (title LIKE ? OR content LIKE ?)"
            args.extend([like, like])
        sql += " ORDER BY kind, id DESC"
        rows = [dict(r) for r in c.execute(sql, args).fetchall()]
    for row in rows:
        row["tags"] = _norm_tags(row.get("tags"))
        row["kindLabel"] = KNOWLEDGE_KIND_LABELS.get(row.get("kind"), row.get("kind"))
    return jsonify({"code": 200, "msg": None, "data": rows}), 200


@bp.post("/api/v2/knowledge")
def knowledge_create():
    denied = access_scope.require_permission(runtime_config.PERM_CONTENT_EDIT)
    if denied is not None:
        return denied
    ensure_schema()
    data = request.get_json(silent=True) or {}
    kind = str(data.get("kind") or "doc").strip()
    if kind not in KNOWLEDGE_KINDS:
        kind = "doc"
    title = str(data.get("title") or "").strip()
    content = str(data.get("content") or "").strip()
    if not title:
        return jsonify({"code": 400, "msg": "标题不能为空", "data": None}), 400
    actor = _actor()
    tags = _norm_tags(data.get("tags"))
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO knowledge_entries (kind,title,content,tags,enabled,created_by,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (kind, title, content, json.dumps(tags, ensure_ascii=False),
             1 if data.get("enabled", True) else 0, actor["name"], _now(), _now()),
        )
        kid = int(cur.lastrowid)
    return jsonify({"code": 200, "msg": "已保存", "data": {"id": kid}}), 200


@bp.patch("/api/v2/knowledge/<int:kid>")
def knowledge_update(kid: int):
    denied = access_scope.require_permission(runtime_config.PERM_CONTENT_EDIT)
    if denied is not None:
        return denied
    ensure_schema()
    data = request.get_json(silent=True) or {}
    with _conn() as c:
        row = c.execute("SELECT id FROM knowledge_entries WHERE id=?", (kid,)).fetchone()
        if row is None:
            return jsonify({"code": 404, "msg": "知识条目不存在", "data": None}), 404
        kind = str(data.get("kind") or "doc").strip()
        if kind not in KNOWLEDGE_KINDS:
            kind = "doc"
        title = str(data.get("title") or "").strip()
        if not title:
            return jsonify({"code": 400, "msg": "标题不能为空", "data": None}), 400
        tags = _norm_tags(data.get("tags"))
        c.execute(
            "UPDATE knowledge_entries SET kind=?,title=?,content=?,tags=?,enabled=?,updated_at=? WHERE id=?",
            (kind, title, str(data.get("content") or "").strip(),
             json.dumps(tags, ensure_ascii=False), 1 if data.get("enabled", True) else 0,
             _now(), kid),
        )
    return jsonify({"code": 200, "msg": "已更新", "data": {"id": kid}}), 200


@bp.delete("/api/v2/knowledge/<int:kid>")
def knowledge_delete(kid: int):
    denied = access_scope.require_permission(runtime_config.PERM_CONTENT_EDIT)
    if denied is not None:
        return denied
    ensure_schema()
    with _conn() as c:
        c.execute("DELETE FROM knowledge_entries WHERE id=?", (kid,))
    return jsonify({"code": 200, "msg": "已删除", "data": None}), 200


@bp.get("/api/v2/knowledge/context")
def knowledge_context():
    denied = access_scope.require_any_permission(
        runtime_config.PERM_CONTENT_EDIT, runtime_config.PERM_MESSAGE_OPERATE
    )
    if denied is not None:
        return denied
    ensure_schema()
    with _conn() as c:
        entries = _knowledge_context_entries(c)
    return jsonify({"code": 200, "msg": None, "data": {
        "entries": entries, "text": knowledge_context_text(),
    }}), 200


# ----------------------------------------------------------------------
# 选题库 / 系列 / 内容复用 API
# ----------------------------------------------------------------------

def _topic_payload(row: dict) -> dict:
    row["stageLabel"] = TOPIC_STAGE_LABELS.get(row.get("stage"), row.get("stage"))
    return row


@bp.get("/api/v2/topics")
def topics_list():
    denied = access_scope.require_permission(runtime_config.PERM_CONTENT_EDIT)
    if denied is not None:
        return denied
    ensure_schema()
    stage = str(request.args.get("stage") or "").strip()
    series = str(request.args.get("series") or "").strip()
    q = str(request.args.get("q") or "").strip()
    with _conn() as c:
        sql = "SELECT * FROM topics WHERE 1=1"
        args = []
        if stage:
            sql += " AND stage=?"
            args.append(stage)
        if series:
            sql += " AND series=?"
            args.append(series)
        if q:
            like = f"%{q}%"
            sql += " AND (title LIKE ? OR script LIKE ? OR note LIKE ? OR series LIKE ?)"
            args.extend([like, like, like, like])
        sql += (" ORDER BY CASE stage WHEN 'inspiration' THEN 0 WHEN 'topic' THEN 1 "
                "WHEN 'script' THEN 2 WHEN 'draft' THEN 3 WHEN 'review' THEN 4 ELSE 5 END, "
                "priority DESC, id DESC")
        rows = [_topic_payload(dict(r)) for r in c.execute(sql, args).fetchall()]
        series_rows = [str(r[0]) for r in c.execute(
            "SELECT DISTINCT series FROM topics WHERE series<>'' ORDER BY series"
        ).fetchall()]
    return jsonify({"code": 200, "msg": None, "data": {"items": rows, "series": series_rows}}), 200


@bp.post("/api/v2/topics")
def topics_create():
    denied = access_scope.require_permission(runtime_config.PERM_CONTENT_EDIT)
    if denied is not None:
        return denied
    ensure_schema()
    data = request.get_json(silent=True) or {}
    title = str(data.get("title") or "").strip()
    if not title:
        return jsonify({"code": 400, "msg": "选题标题不能为空", "data": None}), 400
    stage = str(data.get("stage") or "topic").strip()
    if stage not in TOPIC_STAGES:
        stage = "topic"
    actor = _actor()
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO topics (title,series,stage,script,note,source_content_id,priority,created_by,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (title, str(data.get("series") or "").strip(), stage,
             str(data.get("script") or "").strip(), str(data.get("note") or "").strip(),
             int(data.get("sourceContentId") or 0) or None,
             int(data.get("priority") or 0), actor["name"], _now(), _now()),
        )
        tid = int(cur.lastrowid)
    return jsonify({"code": 200, "msg": "选题已创建", "data": {"id": tid}}), 200


@bp.patch("/api/v2/topics/<int:tid>")
def topics_update(tid: int):
    denied = access_scope.require_permission(runtime_config.PERM_CONTENT_EDIT)
    if denied is not None:
        return denied
    ensure_schema()
    data = request.get_json(silent=True) or {}
    with _conn() as c:
        row = c.execute("SELECT * FROM topics WHERE id=?", (tid,)).fetchone()
        if row is None:
            return jsonify({"code": 404, "msg": "选题不存在", "data": None}), 404
        current = dict(row)
        title = str(data.get("title", current.get("title")) or "").strip()
        if not title:
            return jsonify({"code": 400, "msg": "选题标题不能为空", "data": None}), 400
        stage = str(data.get("stage", current.get("stage")) or "topic").strip()
        if stage not in TOPIC_STAGES:
            stage = "topic"
        c.execute(
            "UPDATE topics SET title=?,series=?,stage=?,script=?,note=?,priority=?,updated_at=? WHERE id=?",
            (title, str(data.get("series", current.get("series")) or "").strip(), stage,
             str(data.get("script", current.get("script")) or "").strip(),
             str(data.get("note", current.get("note")) or "").strip(),
             int(data.get("priority", current.get("priority") or 0)), _now(), tid),
        )
    return jsonify({"code": 200, "msg": "已更新", "data": {"id": tid}}), 200


@bp.delete("/api/v2/topics/<int:tid>")
def topics_delete(tid: int):
    denied = access_scope.require_permission(runtime_config.PERM_CONTENT_EDIT)
    if denied is not None:
        return denied
    ensure_schema()
    with _conn() as c:
        c.execute("DELETE FROM topics WHERE id=?", (tid,))
    return jsonify({"code": 200, "msg": "已删除", "data": None}), 200


@bp.post("/api/v2/topics/<int:tid>/to-content")
def topic_to_content(tid: int):
    """Turn a topic/script into a content draft (with optional platform variants)."""
    denied = access_scope.require_permission(runtime_config.PERM_CONTENT_EDIT)
    if denied is not None:
        return denied
    ensure_schema()
    data = request.get_json(silent=True) or {}
    with _conn() as c:
        row = c.execute("SELECT * FROM topics WHERE id=?", (tid,)).fetchone()
        if row is None:
            return jsonify({"code": 404, "msg": "选题不存在", "data": None}), 404
        topic = dict(row)
        title = str(data.get("title") or topic.get("title") or "").strip()
        body = str(data.get("body") or topic.get("script") or topic.get("note") or "").strip()
        if not title:
            return jsonify({"code": 400, "msg": "内容标题不能为空", "data": None}), 400
        variants = data.get("variants") if isinstance(data.get("variants"), dict) else {}
        actor = _actor()
        cur = c.execute(
            "INSERT INTO contents (title,body,files,review_required,created_by,updated_at,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (title, body, "[]", 1, actor["name"], _now(), _now()),
        )
        cid = int(cur.lastrowid)
        for platform, value in variants.items():
            if not isinstance(value, dict) or not platform:
                continue
            c.execute(
                "INSERT INTO content_variants (content_id,platform,title,body,tags,status,updated_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (cid, str(platform), str(value.get("title") or title),
                 str(value.get("body") or body),
                 json.dumps(_norm_tags(value.get("tags")), ensure_ascii=False),
                 str(value.get("status") or "draft"), _now()),
            )
        c.execute("UPDATE topics SET stage='draft',source_content_id=?,updated_at=? WHERE id=?",
                  (cid, _now(), tid))
    return jsonify({"code": 200, "msg": "已沉淀为内容草稿", "data": {"contentId": cid}}), 200


@bp.post("/api/v2/topics/reuse")
def topics_reuse():
    """Split existing content into platform variants / follow-up series."""
    denied = access_scope.require_permission(runtime_config.PERM_CONTENT_EDIT)
    if denied is not None:
        return denied
    ensure_schema()
    data = request.get_json(silent=True) or {}
    try:
        cid = int(data.get("contentId") or 0)
    except (TypeError, ValueError):
        cid = 0
    if not cid:
        return jsonify({"code": 400, "msg": "缺少 contentId", "data": None}), 400
    with _conn() as c:
        src = c.execute("SELECT * FROM contents WHERE id=?", (cid,)).fetchone()
        if src is None:
            return jsonify({"code": 404, "msg": "源内容不存在", "data": None}), 404
        source = dict(src)
        variants = data.get("variants") if isinstance(data.get("variants"), dict) else {}
        series = str(data.get("series") or "").strip()
        actor = _actor()
        new_cid = None
        if variants:
            cur = c.execute(
                "INSERT INTO contents (title,body,files,review_required,created_by,updated_at,created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (str(data.get("title") or source.get("title")), str(source.get("body") or ""),
                 str(source.get("files") or "[]"), 1, actor["name"], _now(), _now()),
            )
            new_cid = int(cur.lastrowid)
            for platform, value in variants.items():
                if not isinstance(value, dict) or not platform:
                    continue
                c.execute(
                    "INSERT INTO content_variants (content_id,platform,title,body,tags,status,updated_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (new_cid, str(platform), str(value.get("title") or source.get("title")),
                     str(value.get("body") or source.get("body")),
                     json.dumps(_norm_tags(value.get("tags")), ensure_ascii=False),
                     str(value.get("status") or "draft"), _now()),
                )
        if series:
            c.execute(
                "INSERT INTO topics (title,series,stage,note,source_content_id,created_by,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (f"《{source.get('title')}》系列后续", series, "topic",
                 str(data.get("note") or "").strip(), cid, actor["name"], _now(), _now()),
            )
    return jsonify({"code": 200, "msg": "内容复用已生成", "data": {
        "contentId": new_cid, "topicCreated": bool(series),
    }}), 200


# ----------------------------------------------------------------------
# Campaign 工作台 API
# ----------------------------------------------------------------------

def _campaign_metrics(camp: dict) -> dict:
    item = dict(camp)
    cid = int(item.get("id") or 0)
    item["goal"] = item.get("goal") or ""
    item["mainLink"] = item.get("main_link") or item.get("mainLink") or ""
    item["status"] = item.get("status") or "active"
    item["review"] = item.get("review") or ""
    content_ids = []
    with _conn() as c:
        content_ids = [int(r[0]) for r in c.execute(
            "SELECT content_id FROM campaign_contents WHERE campaign_id=?", (cid,)
        ).fetchall()]
        if content_ids:
            item["contents"] = [dict(r) for r in c.execute(
                "SELECT id,title FROM contents WHERE id IN ({})".format(",".join("?" for _ in content_ids)),
                content_ids,
            ).fetchall()]
    item["contentCount"] = len(content_ids)
    leads = 0
    deal_amount = 0.0
    try:
        import dm_ops
        with dm_ops.get_conn() as c:
            lead_rows = [dict(r) for r in c.execute(
                "SELECT id,deal_amount FROM dm_contacts WHERE campaign_id=?", (cid,)
            ).fetchall()]
            leads = len(lead_rows)
            deal_amount = round(sum(float(r.get("deal_amount") or 0) for r in lead_rows), 2)
    except Exception as exc:
        logger.warning("read campaign leads failed: {}", exc)
    item["leads"] = leads
    item["dealAmount"] = deal_amount
    budget = float(item.get("budget") or 0)
    item["roi"] = round((deal_amount - budget) / budget, 3) if budget > 0 else None
    item["costPerLead"] = round(budget / leads, 2) if leads else None
    return item


@bp.get("/api/v2/campaigns")
def campaigns_list():
    denied = access_scope.require_permission(runtime_config.PERM_PUBLISH_EXECUTE)
    if denied is not None:
        return denied
    ensure_schema()
    with _conn() as c:
        camps = [dict(r) for r in c.execute("SELECT * FROM campaigns ORDER BY id DESC").fetchall()]
    return jsonify({"code": 200, "msg": None, "data": [_campaign_metrics(cp) for cp in camps]}), 200


@bp.post("/api/v2/campaigns")
def campaigns_create():
    denied = access_scope.require_permission(runtime_config.PERM_PUBLISH_EXECUTE)
    if denied is not None:
        return denied
    ensure_schema()
    data = request.get_json(silent=True) or {}
    name = str(data.get("name") or "").strip()
    if not name:
        return jsonify({"code": 400, "msg": "活动名称不能为空", "data": None}), 400
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO campaigns (name,budget,goal,main_link,status,start_at,end_at,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (name, float(data.get("budget") or 0),
             str(data.get("goal") or "").strip(), str(data.get("mainLink") or "").strip(),
             str(data.get("status") or "active").strip(),
             str(data.get("startAt") or "").strip(), str(data.get("endAt") or "").strip(),
             _now(), _now()),
        )
        cid = int(cur.lastrowid)
    return jsonify({"code": 200, "msg": "活动已创建", "data": {"id": cid}}), 200


@bp.patch("/api/v2/campaigns/<int:cid>")
def campaigns_update(cid: int):
    denied = access_scope.require_permission(runtime_config.PERM_PUBLISH_EXECUTE)
    if denied is not None:
        return denied
    ensure_schema()
    data = request.get_json(silent=True) or {}
    with _conn() as c:
        row = c.execute("SELECT * FROM campaigns WHERE id=?", (cid,)).fetchone()
        if row is None:
            return jsonify({"code": 404, "msg": "活动不存在", "data": None}), 404
        cur = dict(row)
        name = str(data.get("name", cur.get("name")) or "").strip()
        if not name:
            return jsonify({"code": 400, "msg": "活动名称不能为空", "data": None}), 400
        c.execute(
            "UPDATE campaigns SET name=?,budget=?,goal=?,main_link=?,status=?,review=?,start_at=?,end_at=?,updated_at=? WHERE id=?",
            (name, float(data.get("budget", cur.get("budget") or 0)),
             str(data.get("goal", cur.get("goal")) or "").strip(),
             str(data.get("mainLink", cur.get("main_link")) or "").strip(),
             str(data.get("status", cur.get("status")) or "active").strip(),
             str(data.get("review", cur.get("review")) or "").strip(),
             str(data.get("startAt", cur.get("start_at")) or "").strip(),
             str(data.get("endAt", cur.get("end_at")) or "").strip(), _now(), cid),
        )
    return jsonify({"code": 200, "msg": "已更新", "data": {"id": cid}}), 200


@bp.delete("/api/v2/campaigns/<int:cid>")
def campaigns_delete(cid: int):
    denied = access_scope.require_permission(runtime_config.PERM_PUBLISH_EXECUTE)
    if denied is not None:
        return denied
    ensure_schema()
    with _conn() as c:
        c.execute("DELETE FROM campaign_contents WHERE campaign_id=?", (cid,))
        c.execute("DELETE FROM campaigns WHERE id=?", (cid,))
    return jsonify({"code": 200, "msg": "已删除", "data": None}), 200


@bp.post("/api/v2/campaigns/<int:cid>/contents")
def campaigns_link_contents(cid: int):
    denied = access_scope.require_permission(runtime_config.PERM_PUBLISH_EXECUTE)
    if denied is not None:
        return denied
    ensure_schema()
    data = request.get_json(silent=True) or {}
    ids = []
    for value in data.get("contentIds") or []:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    ids = list(dict.fromkeys(ids))[:200]
    with _conn() as c:
        row = c.execute("SELECT id FROM campaigns WHERE id=?", (cid,)).fetchone()
        if row is None:
            return jsonify({"code": 404, "msg": "活动不存在", "data": None}), 404
        for content_id in ids:
            c.execute(
                "INSERT OR IGNORE INTO campaign_contents (campaign_id,content_id,created_at) VALUES (?,?,?)",
                (cid, content_id, _now()),
            )
    return jsonify({"code": 200, "msg": "已关联 {} 条内容".format(len(ids)), "data": None}), 200


# ----------------------------------------------------------------------
# 报表行动建议 API（P1-9）
# ----------------------------------------------------------------------

def _recommendations(days: int = 7) -> dict:
    days = max(1, min(int(days or 7), 90))
    baseline = []
    best = []
    worst = []
    publish_windows = []
    anomalies = []
    try:
        import publish_jobs
        with publish_jobs.get_conn() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM content_stats WHERE content_key IS NOT NULL AND content_key!='' "
                "ORDER BY plays DESC"
            ).fetchall()]
    except Exception as exc:
        logger.warning("read content_stats failed: {}", exc)
        rows = []
    if not rows:
        return {"hasData": False, "baseline": [], "best": [], "worst": [],
                "publishWindows": [], "anomalies": [], "text": "暂无内容数据，先同步平台作品数据后再生成建议。"}
    agg = {}
    for row in rows:
        pid = int(row.get("platform") or 0)
        bucket = agg.setdefault(pid, {"plays": 0, "likes": 0, "comments": 0, "n": 0})
        bucket["plays"] += int(row.get("plays") or 0)
        bucket["likes"] += int(row.get("likes") or 0)
        bucket["comments"] += int(row.get("comments") or 0)
        bucket["n"] += 1
    for pid, value in agg.items():
        n = value["n"] or 1
        baseline.append({
            "platform": pid, "name": PLATFORM_NAMES.get(pid, "未知平台"),
            "avgPlays": round(value["plays"] / n),
            "avgLikes": round(value["likes"] / n, 1),
            "avgComments": round(value["comments"] / n, 1),
            "contents": value["n"],
        })
    ranked = [r for r in rows if int(r.get("plays") or 0) > 0]
    ranked.sort(key=lambda r: int(r.get("plays") or 0), reverse=True)
    for r in ranked[:5]:
        best.append({"title": r.get("title") or "未命名", "platform": PLATFORM_NAMES.get(int(r.get("platform") or 0), ""),
                     "plays": int(r.get("plays") or 0), "likes": int(r.get("likes") or 0),
                     "comments": int(r.get("comments") or 0)})
    for r in ranked[-5:]:
        worst.append({"title": r.get("title") or "未命名", "platform": PLATFORM_NAMES.get(int(r.get("platform") or 0), ""),
                      "plays": int(r.get("plays") or 0), "likes": int(r.get("likes") or 0),
                      "comments": int(r.get("comments") or 0)})
    hour_buckets = {}
    for r in ranked[:20]:
        published = str(r.get("published_at") or "").strip()
        if not published or len(published) < 13:
            continue
        try:
            hour = int(published[11:13])
        except ValueError:
            hour = -1
        if 0 <= hour < 24:
            hour_buckets[hour] = hour_buckets.get(hour, 0) + 1
    if hour_buckets:
        top_hours = sorted(hour_buckets.items(), key=lambda kv: kv[1], reverse=True)[:3]
        publish_windows = [{"hour": h, "label": "{}:00-{}:00".format(h, h + 1), "count": n} for h, n in top_hours]
    for r in rows:
        pid = int(r.get("platform") or 0)
        bucket = agg.get(pid)
        if not bucket:
            continue
        avg = bucket["plays"] / max(bucket["n"], 1)
        plays = int(r.get("plays") or 0)
        if avg >= 100 and plays < avg * 0.5:
            anomalies.append({"title": r.get("title") or "未命名",
                              "platform": PLATFORM_NAMES.get(pid, ""),
                              "plays": plays, "avgPlays": round(avg)})
    anomalies = anomalies[:6]
    lines = ["下一条怎么改（行动建议）"]
    if best:
        lines.append("可复刻：{}（{}，播放 {}）".format(best[0]["title"], best[0]["platform"], best[0]["plays"]))
    if publish_windows:
        lines.append("建议发布时间：" + "、".join(w["label"] for w in publish_windows))
    if anomalies:
        lines.append("需排查 {} 条低于基线的内容，优先核对标题、开头与发布时间".format(len(anomalies)))
    if len(lines) == 1:
        lines.append("数据积累不足，继续发布并同步数据后再诊断。")
    return {
        "hasData": True, "baseline": baseline, "best": best, "worst": worst,
        "publishWindows": publish_windows, "anomalies": anomalies,
        "text": "\n".join(lines),
    }


@bp.get("/api/v2/insights/recommendations")
def insights_recommendations():
    denied = access_scope.require_permission(runtime_config.PERM_PUBLISH_EXECUTE)
    if denied is not None:
        return denied
    days = request.args.get("days", 7)
    return jsonify({"code": 200, "msg": None, "data": _recommendations(days)}), 200


def register(app) -> None:
    ensure_schema()
    app.register_blueprint(bp)
