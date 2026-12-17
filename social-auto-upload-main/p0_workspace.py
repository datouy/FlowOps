# -*- coding: utf-8 -*-
"""P0 collaboration primitives: lead ownership, comment intent, and work items.

The module deliberately keeps the existing DM/comment/publish tables as the
source of truth.  It adds only the state needed for a team workflow and derives
the actionable queue from those tables, so the same task cannot disappear just
because one page stopped polling.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from typing import Any

from flask import Blueprint, jsonify, request

import access_scope
import dm_ops
import publish_jobs
import runtime_config
from conf import BASE_DIR
from db_utils import connect
from utils.log import logger

bp = Blueprint("p0_workspace", __name__)

HIGH_INTENT_PATTERNS = (
    "多少钱", "价格", "报价", "费用", "怎么买", "哪里买", "购买", "下单",
    "预约", "报名", "咨询", "联系方式", "加微信", "加v", "私信", "链接",
    "地址", "电话", "订金", "定金", "优惠", "团购", "档期", "名额",
)
MEDIUM_INTENT_PATTERNS = (
    "了解", "详情", "资料", "产品", "规格", "适合", "效果", "怎么用",
    "有货吗", "发货", "服务", "方案", "评论", "看看", "请问",
)
NEGATIVE_PATTERNS = (
    "骗", "骗子", "虚假", "垃圾", "避雷", "差评", "太差", "失望", "投诉",
    "退款", "退钱", "维权", "曝光", "坑人", "不推荐", "割韭菜", "黑心",
)


PUBLISH_RESULT_LABELS = (
    ("success", "成功"),
    ("failed", "失败"),
    ("skipped", "跳过"),
    ("cancelled", "取消"),
    ("draft", "草稿"),
    ("submitted", "已提交"),
    ("processing", "处理中"),
    ("scheduled", "已排期"),
)


def _friendly_error_text(value: Any) -> str:
    """Turn a publish error into a short Chinese sentence safe for task lists."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return ""
    lowered = text.lower()
    credential_problem = any(word in text for word in ("不存在", "失效", "登录", "无法读取", "损坏")) or any(
        word in lowered for word in ("missing", "expired", "invalid", "decrypt", "corrupt", "not found")
    )
    if ("cookie" in lowered or "凭据" in text) and credential_problem:
        return "登录凭据不存在或已失效，请重新登录"
    base = str(BASE_DIR)
    if base:
        text = re.sub(re.escape(base), "", text, flags=re.IGNORECASE)
    text = re.sub(r"(?:cookiesFile[\\/])[^\s，。；;]+", "本机凭据", text, flags=re.IGNORECASE)
    text = re.sub(r"[A-Za-z]:\\[^\s，。；;]+", "本机文件", text)
    text = re.sub(
        r"(^|[\s(（:：])/(?:opt|app|home|root|srv|var|tmp|Users|private|mnt|data)/[^\s，。；;]+",
        r"\1本机文件",
        text,
        flags=re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", text).strip(" :：;；")


def _friendly_publish_detail(result: Any, first_error: Any = "") -> str:
    """Convert publish job count JSON into a readable Chinese work-item detail."""
    parsed = result
    if isinstance(result, str):
        text = result.strip()
        if text.startswith("{") and text.endswith("}"):
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                parsed = None
        else:
            parsed = None
    if isinstance(parsed, dict) and any(key in parsed for key, _label in PUBLISH_RESULT_LABELS):
        counts = []
        for key, label in PUBLISH_RESULT_LABELS:
            try:
                count = int(parsed.get(key) or 0)
            except (TypeError, ValueError):
                count = 0
            if count > 0:
                counts.append(f"{label} {count} 项")
        summary = "，".join(counts) or "暂无发布结果"
        reason = _friendly_error_text(first_error)
        tail = reason or "请到「发布记录」查看具体原因"
        return f"{summary}；{tail}"[:300]
    text = _friendly_error_text(result)
    return (text or "请到「发布记录」查看具体原因")[:300]


def _friendly_job_detail(status: str, result: Any, first_error: Any = "") -> str:
    if status == "pending_review":
        return "内容待审核，通过后可继续排期发布"
    return _friendly_publish_detail(result, first_error)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _norm_dt(value: Any, fallback: str = "") -> str:
    text = str(value or "").strip().replace("T", " ").replace("Z", "")
    if not text:
        return fallback
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(text[:19], fmt)
            return parsed.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return fallback


def _parse_dt(value: Any) -> datetime | None:
    text = _norm_dt(value)
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _actor() -> dict:
    identity = access_scope.current_identity() or {}
    name = str(identity.get("display_name") or identity.get("user") or "local-admin")
    return {
        "user_id": int(identity.get("user_id") or 0),
        "username": str(identity.get("user") or "local-admin"),
        "name": name,
    }


def _column(conn, table: str, name: str, ddl: str) -> None:
    columns = {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")}
    if name not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def ensure_schema() -> None:
    """Create additive P0 state on existing installations."""
    with dm_ops.get_conn() as conn:
        import ops_schema

        ops_schema.ensure_core_schema(conn)
        for name, ddl in (
            ("owner_user_id", "INTEGER DEFAULT 0"),
            ("owner_name", "TEXT DEFAULT ''"),
            ("next_follow_up_at", "DATETIME"),
            ("follow_up_status", "TEXT DEFAULT 'none'"),
            ("last_follow_up_at", "DATETIME"),
        ):
            _column(conn, "dm_contacts", name, ddl)
        for name, ddl in (
            ("intent_level", "TEXT DEFAULT 'low'"),
            ("risk_level", "TEXT DEFAULT 'normal'"),
            ("processing_status", "TEXT DEFAULT 'pending'"),
            ("classification_reason", "TEXT DEFAULT ''"),
            ("converted_contact_id", "INTEGER DEFAULT 0"),
            ("conversion_note", "TEXT DEFAULT ''"),
        ):
            _column(conn, "comment_items", name, ddl)
        conn.execute("""CREATE TABLE IF NOT EXISTS lead_stage_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_id INTEGER NOT NULL,
            from_stage TEXT DEFAULT '',
            to_stage TEXT NOT NULL,
            note TEXT DEFAULT '',
            actor_name TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS lead_follow_ups (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            contact_id INTEGER NOT NULL,
            owner_user_id INTEGER DEFAULT 0,
            owner_name TEXT DEFAULT '',
            due_at DATETIME,
            status TEXT DEFAULT 'pending',
            note TEXT DEFAULT '',
            completed_at DATETIME,
            created_by TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS ops_work_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dedupe_key TEXT NOT NULL UNIQUE,
            item_type TEXT NOT NULL DEFAULT '',
            source_type TEXT NOT NULL DEFAULT '',
            source_id TEXT DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            detail TEXT DEFAULT '',
            priority TEXT DEFAULT 'normal',
            status TEXT DEFAULT 'open',
            owner_user_id INTEGER DEFAULT 0,
            owner_name TEXT DEFAULT '',
            due_at DATETIME,
            claimed_at DATETIME,
            snoozed_until DATETIME,
            completed_at DATETIME,
            completion_note TEXT DEFAULT '',
            route TEXT DEFAULT '',
            payload TEXT DEFAULT '{}',
            auto_source INTEGER DEFAULT 1,
            last_seen_at DATETIME,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS ops_work_item_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            work_item_id INTEGER NOT NULL,
            action TEXT NOT NULL DEFAULT '',
            actor_name TEXT DEFAULT '',
            detail TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lead_follow_due ON dm_contacts(follow_up_status,next_follow_up_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lead_owner ON dm_contacts(owner_user_id,owner_name)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lead_stage_history ON lead_stage_history(contact_id,created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_lead_followups_contact ON lead_follow_ups(contact_id,created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_comment_work_queue ON comment_items(processing_status,intent_level,risk_level)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_work_items_queue ON ops_work_items(status,priority,due_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_work_items_owner ON ops_work_items(owner_user_id,owner_name,status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_work_events_item ON ops_work_item_events(work_item_id,created_at)")
        rows = [dict(row) for row in conn.execute(
            "SELECT id,content,intent_level,risk_level,processing_status,replied_at "
            "FROM comment_items ORDER BY id DESC LIMIT 5000"
        ).fetchall()]
        if rows:
            annotate_comment_rows(conn, rows)
        conn.commit()


def classify_comment(content: str) -> dict:
    text = str(content or "").strip().lower()
    negative_hits = [word for word in NEGATIVE_PATTERNS if word in text]
    high_hits = [word for word in HIGH_INTENT_PATTERNS if word in text]
    medium_hits = [word for word in MEDIUM_INTENT_PATTERNS if word in text]
    if high_hits:
        level = "high"
    elif medium_hits:
        level = "medium"
    else:
        level = "low"
    reason = []
    if high_hits:
        reason.append("商机词：" + "、".join(high_hits[:4]))
    elif medium_hits:
        reason.append("咨询词：" + "、".join(medium_hits[:4]))
    if negative_hits:
        reason.append("风险词：" + "、".join(negative_hits[:4]))
    return {
        "intent_level": level,
        "risk_level": "negative" if negative_hits else "normal",
        "classification_reason": "；".join(reason)[:300],
    }


def annotate_comment_rows(conn, rows: list[dict]) -> list[dict]:
    """Classify existing rows in place and persist only changed values."""
    for row in rows:
        result = classify_comment(row.get("content") or "")
        row.update(result)
        row["processing_status"] = row.get("processing_status") or "pending"
        if row.get("replied_at") and row["processing_status"] == "pending":
            row["processing_status"] = "replied"
        conn.execute(
            "UPDATE comment_items SET intent_level=?,risk_level=?,classification_reason=?,"
            "processing_status=? WHERE id=?",
            (
                row["intent_level"], row["risk_level"],
                row["classification_reason"], row["processing_status"],
                int(row["id"]),
            ),
        )
    return rows


def _user_directory() -> list[dict]:
    db = BASE_DIR / "db" / "database.db"
    if not db.is_file():
        return [{"id": 0, "username": "local-admin", "displayName": "本机运营", "role": "admin"}]
    try:
        with connect(db, timeout=10) as conn:
            rows = [dict(row) for row in conn.execute(
                "SELECT id,username,display_name,role FROM users WHERE disabled=0 "
                "ORDER BY display_name,username"
            ).fetchall()]
    except Exception:
        rows = []
    result = [{
        "id": int(row.get("id") or 0),
        "username": str(row.get("username") or ""),
        "displayName": str(row.get("display_name") or row.get("username") or ""),
        "role": str(row.get("role") or ""),
    } for row in rows]
    if not result:
        result.append({"id": 0, "username": "local-admin", "displayName": "本机运营", "role": "admin"})
    return result


def _owner_for(value: Any) -> tuple[int, str]:
    raw = str(value or "").strip()
    if not raw:
        return 0, ""
    for user in _user_directory():
        if raw in {str(user["id"]), user["username"], user["displayName"]}:
            return int(user["id"]), str(user["displayName"] or user["username"])
    return 0, raw[:80]


def record_stage_change(
    conn, contact_id: int, from_stage: str, to_stage: str,
    note: str = "", actor_name: str = "system",
) -> None:
    if str(from_stage or "") == str(to_stage or ""):
        return
    conn.execute(
        "INSERT INTO lead_stage_history(contact_id,from_stage,to_stage,note,actor_name,created_at) "
        "VALUES (?,?,?,?,?,?)",
        (int(contact_id), str(from_stage or ""), str(to_stage or ""),
         str(note or "")[:500], str(actor_name or "system")[:80], _now()),
    )


def _lead_row_metrics(row: dict, now: datetime) -> dict:
    item = dict(row)
    first_in = _parse_dt(item.get("first_inbound_at"))
    first_out = _parse_dt(item.get("first_outbound_at"))
    last_in = _parse_dt(item.get("last_inbound_at"))
    last_out = _parse_dt(item.get("last_outbound_at"))
    item["first_response_minutes"] = (
        max(0, int((first_out - first_in).total_seconds() / 60))
        if first_in and first_out and first_out >= first_in else None
    )
    item["unanswered_hours"] = (
        max(0, int((now - last_in).total_seconds() / 3600))
        if last_in and (not last_out or last_out < last_in) else 0
    )
    due = _parse_dt(item.get("next_follow_up_at"))
    status = str(item.get("follow_up_status") or "none")
    if status in {"done", "none"} or not due:
        queue = "none" if status != "done" else "done"
    elif due < now:
        queue = "overdue"
    elif due.date() == now.date():
        queue = "today"
    else:
        queue = "upcoming"
    item["follow_up_queue"] = queue
    item["follow_up_overdue_hours"] = (
        max(0, int((now - due).total_seconds() / 3600)) if queue == "overdue" else 0
    )
    return item


def _lead_workbench() -> dict:
    owner = str(request.args.get("owner") or "").strip()
    queue = str(request.args.get("queue") or "all").strip()
    platform = str(request.args.get("platform") or "").strip()
    stage = str(request.args.get("stage") or "").strip()
    keyword = str(request.args.get("q") or "").strip()
    try:
        limit = max(1, min(int(request.args.get("limit") or 500), 1000))
    except (TypeError, ValueError):
        limit = 500
    scope_sql, scope_args = dm_ops.account_scope_sql("c.platform", "c.account")
    visible_sql = dm_ops._visible_message_sql("x", "c")
    sort_time = dm_ops._message_sort_time_sql("x")
    sort_order = dm_ops._message_sort_order_sql("x")
    sql = f"""SELECT c.*, m.content AS last_content, m.direction AS last_direction,
        m.sent_at AS last_message_time, m.sort_at AS last_sort_at,
        (SELECT MIN({dm_ops._message_sort_time_sql('x')}) FROM messages x
            WHERE x.contact_id=c.id AND x.direction='inbound' AND {visible_sql}) AS first_inbound_at,
        (SELECT MIN({dm_ops._message_sort_time_sql('x')}) FROM messages x
            WHERE x.contact_id=c.id AND x.direction='outbound' AND {visible_sql}) AS first_outbound_at,
        (SELECT MAX({dm_ops._message_sort_time_sql('x')}) FROM messages x
            WHERE x.contact_id=c.id AND x.direction='inbound' AND {visible_sql}) AS last_inbound_at,
        (SELECT MAX({dm_ops._message_sort_time_sql('x')}) FROM messages x
            WHERE x.contact_id=c.id AND x.direction='outbound' AND {visible_sql}) AS last_outbound_at,
        (SELECT COUNT(*) FROM messages x WHERE x.contact_id=c.id AND x.direction='inbound'
            AND x.status='new' AND {visible_sql}) AS unread_count
        FROM dm_contacts c LEFT JOIN messages m ON m.id=(SELECT x.id FROM messages x
            WHERE x.contact_id=c.id AND {visible_sql}
            ORDER BY {sort_time} DESC, {sort_order} DESC, x.id DESC LIMIT 1)
        WHERE COALESCE(c.account_deleted,0)=0{scope_sql}"""
    args = list(scope_args)
    if platform:
        sql += " AND c.platform=?"
        args.append(platform)
    if stage:
        sql += " AND c.stage=?"
        args.append(stage)
    if keyword:
        like = f"%{keyword}%"
        sql += " AND (c.nickname LIKE ? OR c.contact_info LIKE ? OR c.notes LIKE ? OR c.source_content LIKE ?)"
        args.extend([like, like, like, like])
    sql += " ORDER BY COALESCE(c.next_follow_up_at,'9999-12-31') ASC, c.id DESC LIMIT ?"
    args.append(limit)
    now = datetime.now()
    with dm_ops.get_conn() as conn:
        rows = [dm_ops._decorate_contact(dict(row)) for row in conn.execute(sql, args).fetchall()]
    items = [_lead_row_metrics(row, now) for row in rows]
    actor = _actor()
    if owner == "me":
        items = [row for row in items if row.get("owner_name") == actor["name"]]
    elif owner == "unassigned":
        items = [row for row in items if not row.get("owner_name")]
    elif owner:
        items = [row for row in items if owner in {str(row.get("owner_name") or ""), str(row.get("owner_user_id") or "")}]
    if queue != "all":
        items = [row for row in items if row.get("follow_up_queue") == queue]
    first_responses = [row["first_response_minutes"] for row in items if row.get("first_response_minutes") is not None]
    metrics = {
        "total": len(items),
        "overdue": sum(1 for row in items if row.get("follow_up_queue") == "overdue"),
        "today": sum(1 for row in items if row.get("follow_up_queue") == "today"),
        "unassigned": sum(1 for row in items if not row.get("owner_name")),
        "mine": sum(1 for row in items if row.get("owner_name") == actor["name"]),
        "first_response_minutes_avg": round(sum(first_responses) / len(first_responses)) if first_responses else None,
        "longest_unanswered_hours": max((int(row.get("unanswered_hours") or 0) for row in items), default=0),
    }
    return {"items": items, "metrics": metrics, "members": _user_directory()}


def _contact(contact_id: int) -> dict | None:
    with dm_ops.get_conn() as conn:
        row = conn.execute("SELECT * FROM dm_contacts WHERE id=?", (int(contact_id),)).fetchone()
        return dict(row) if row else None


def _in_scope(contact: dict) -> bool:
    return access_scope.account_in_scope(
        account_name=str(contact.get("account") or ""),
    )


def _upsert_work_item(
    conn, *, dedupe_key: str, item_type: str, source_type: str,
    source_id: str, title: str, detail: str, priority: str, route: str,
    due_at: str = "", payload: dict | None = None,
    owner_user_id: int = 0, owner_name: str = "",
) -> int:
    now = _now()
    conn.execute("""INSERT INTO ops_work_items
        (dedupe_key,item_type,source_type,source_id,title,detail,priority,status,
         due_at,route,payload,auto_source,last_seen_at,created_at,updated_at)
        VALUES (?,?,?,?,?,?,?,'open',?,?,?,1,?,?,?)
        ON CONFLICT(dedupe_key) DO UPDATE SET
            item_type=excluded.item_type,source_type=excluded.source_type,
            source_id=excluded.source_id,title=excluded.title,detail=excluded.detail,
            priority=excluded.priority,due_at=excluded.due_at,route=excluded.route,
            payload=excluded.payload,last_seen_at=excluded.last_seen_at,
            updated_at=excluded.updated_at,
            status=CASE WHEN ops_work_items.completed_at IS NOT NULL
                         AND COALESCE(ops_work_items.due_at,'')<>COALESCE(excluded.due_at,'')
                        THEN 'open' ELSE ops_work_items.status END,
            completed_at=CASE WHEN ops_work_items.completed_at IS NOT NULL
                               AND COALESCE(ops_work_items.due_at,'')<>COALESCE(excluded.due_at,'')
                              THEN NULL ELSE ops_work_items.completed_at END
        """, (
        dedupe_key, item_type, source_type, str(source_id), title[:300], detail[:1000],
        priority, due_at or None, route[:500],
        json.dumps(payload or {}, ensure_ascii=False), now, now, now,
    ))
    if owner_user_id or owner_name:
        conn.execute(
            "UPDATE ops_work_items SET owner_user_id=?,owner_name=?,status=CASE WHEN status='open' "
            "THEN 'claimed' ELSE status END,updated_at=? WHERE dedupe_key=?",
            (int(owner_user_id or 0), str(owner_name or ""), now, dedupe_key),
        )
    row = conn.execute("SELECT id FROM ops_work_items WHERE dedupe_key=?", (dedupe_key,)).fetchone()
    return int(row["id"])


def sync_work_items() -> int:
    """Materialize current actionable state into the shared work queue."""
    ensure_schema()
    now = datetime.now()
    seen: dict[str, set[str]] = {key: set() for key in (
        "lead_followup", "comment", "message", "publish", "review", "account",
    )}
    with dm_ops.get_conn() as conn:
        scope_sql, scope_args = dm_ops.account_scope_sql("platform", "account")
        contacts = [dict(row) for row in conn.execute(
            f"SELECT * FROM dm_contacts WHERE COALESCE(account_deleted,0)=0"
            f" AND next_follow_up_at IS NOT NULL AND follow_up_status IN ('pending','snoozed'){scope_sql}",
            scope_args,
        ).fetchall()]
        for contact in contacts:
            if not _in_scope(contact):
                continue
            due = _norm_dt(contact.get("next_follow_up_at"))
            if not due:
                continue
            overdue = due < _now()
            key = f"lead-followup:{contact['id']}"
            seen["lead_followup"].add(key)
            _upsert_work_item(
                conn, dedupe_key=key, item_type="lead_followup", source_type="lead",
                source_id=str(contact["id"]),
                title=f"跟进 {contact.get('nickname') or '匿名客户'}",
                detail=(contact.get("notes") or "确认客户需求并更新下一步")[:300],
                priority="urgent" if overdue and contact.get("intent") == "high" else ("high" if overdue else "normal"),
                due_at=due, route=f"/inbox?view=messages&contact={contact['id']}",
                payload={"contactId": contact["id"], "platform": contact.get("platform")},
                owner_user_id=int(contact.get("owner_user_id") or 0),
                owner_name=str(contact.get("owner_name") or ""),
            )
        comments = [dict(row) for row in conn.execute(
            "SELECT * FROM comment_items WHERE COALESCE(processing_status,'pending')='pending' "
            "AND (intent_level='high' OR risk_level='negative') ORDER BY id DESC LIMIT 500"
        ).fetchall()]
        comments = annotate_comment_rows(conn, comments)
        for comment in comments:
            if not access_scope.account_in_scope(
                account_id=comment.get("account_id"), account_name=comment.get("account"),
            ):
                continue
            key = f"comment:{comment['id']}"
            seen["comment"].add(key)
            _upsert_work_item(
                conn, dedupe_key=key, item_type="comment_review", source_type="comment",
                source_id=str(comment["id"]),
                title=("负面评论待处理：" if comment.get("risk_level") == "negative" else "高意向评论待跟进：")
                + (comment.get("author") or "匿名用户"),
                detail=(comment.get("content") or "")[:300],
                priority="urgent" if comment.get("risk_level") == "negative" else "high",
                due_at=now.strftime("%Y-%m-%d %H:%M:%S"),
                route=f"/inbox?view=comments&comment={comment['id']}",
                payload={"commentId": comment["id"], "reason": comment.get("classification_reason")},
            )
        pending = [dict(row) for row in conn.execute(
            f"SELECT id,nickname,platform,account,notes,intent,last_inbound_at,"
            f" (SELECT COUNT(*) FROM messages x WHERE x.contact_id=dm_contacts.id "
            f"  AND x.direction='inbound' AND x.status='new') AS unread_count "
            f"FROM dm_contacts WHERE COALESCE(account_deleted,0)=0{scope_sql}", scope_args
        ).fetchall()]
        for contact in pending:
            if int(contact.get("unread_count") or 0) <= 0 or not _in_scope(contact):
                continue
            key = f"message:{contact['id']}"
            seen["message"].add(key)
            _upsert_work_item(
                conn, dedupe_key=key, item_type="message_reply", source_type="message",
                source_id=str(contact["id"]),
                title=f"回复 {contact.get('nickname') or '匿名客户'}",
                detail=f"{int(contact.get('unread_count') or 0)} 条新消息待处理",
                priority="high" if contact.get("intent") == "high" else "normal",
                due_at=_norm_dt(contact.get("last_inbound_at")),
                route=f"/inbox?view=messages&contact={contact['id']}",
                payload={"contactId": contact["id"]},
            )
        conn.commit()

    with publish_jobs.get_conn() as conn:
        jobs = [dict(row) for row in conn.execute(
            "SELECT id,title,status,result,account_list,created_at FROM jobs "
            "WHERE status IN ('failed','pending_review') ORDER BY id DESC LIMIT 1000"
        ).fetchall()]
        jobs = [row for row in access_scope.filter_jobs(jobs)]
        item_errors: dict[int, str] = {}
        if jobs:
            try:
                job_ids = [int(job["id"]) for job in jobs]
                # 一次最多取 1000 个任务；较老的 SQLite 只有 999 个绑定变量，
                # 分批查询既兼容旧环境，也避免一条超长 IN 语句拖慢同步。
                for offset in range(0, len(job_ids), 400):
                    chunk = job_ids[offset:offset + 400]
                    placeholders = ",".join("?" for _ in chunk)
                    error_rows = conn.execute(
                        "SELECT job_id,error FROM publish_items "
                        f"WHERE job_id IN ({placeholders}) AND COALESCE(error,'')<>'' "
                        "ORDER BY CASE status WHEN 'failed' THEN 0 WHEN 'skipped' THEN 1 ELSE 2 END, id DESC",
                        chunk,
                    ).fetchall()
                    for row in error_rows:
                        item_errors.setdefault(int(row["job_id"]), str(row["error"] or ""))
            except Exception as exc:
                logger.debug("读取发布失败原因失败，使用任务摘要: {}", exc)
        with dm_ops.get_conn() as dm_conn:
            for job in jobs:
                status = str(job.get("status") or "")
                if status == "failed":
                    kind, item_type, title, priority = "publish", "publish_failed", "发布失败：", "high"
                    route = "/insights?view=works"
                elif status == "pending_review":
                    kind, item_type, title, priority = "review", "review", "待审核：", "normal"
                    route = "/content?view=review"
                else:
                    continue
                key = f"job:{kind}:{job['id']}"
                seen[kind].add(key)
                _upsert_work_item(
                    dm_conn, dedupe_key=key, item_type=item_type, source_type="job",
                    source_id=str(job["id"]), title=title + str(job.get("title") or "未命名任务"),
                    detail=_friendly_job_detail(
                        status, job.get("result"), item_errors.get(int(job["id"]), ""),
                    ),
                    priority=priority, due_at=job.get("created_at"), route=route,
                    payload={"jobId": job["id"], "status": status},
                )
            dm_conn.commit()

    account_scan_ok = True
    try:
        accounts = access_scope.filter_accounts(publish_jobs.latest_account_status())
    except Exception:
        account_scan_ok = False
        accounts = []
    with dm_ops.get_conn() as conn:
        for account in accounts:
            if account.get("alive"):
                continue
            account_id = int(account.get("account_id") or account.get("id") or 0)
            if not account_id:
                continue
            key = f"account:{account_id}"
            seen["account"].add(key)
            _upsert_work_item(
                conn, dedupe_key=key, item_type="account_attention", source_type="account",
                source_id=str(account_id),
                title=f"账号异常：{account.get('account_name') or account.get('name') or account_id}",
                detail="登录态失效，请重新扫码授权", priority="urgent",
                due_at=account.get("checked_at") or _now(),
                route="/settings?view=accounts&filter=attention",
                payload={"accountId": account_id},
            )
        # Close work items whose source has actually recovered or was handled.
        for source_type, keys in seen.items():
            if source_type == "account" and not account_scan_ok:
                continue
            stale = [dict(row) for row in conn.execute(
                "SELECT id,dedupe_key FROM ops_work_items WHERE source_type=? AND auto_source=1 "
                "AND status IN ('open','claimed','snoozed')", (source_type,)
            ).fetchall()]
            for item in stale:
                if item["dedupe_key"] in keys:
                    continue
                conn.execute(
                    "UPDATE ops_work_items SET status='done',completed_at=?,completion_note=?,"
                    "updated_at=? WHERE id=?",
                    (_now(), "来源已恢复或处理完成", _now(), int(item["id"])),
                )
        conn.commit()
    return sum(len(keys) for keys in seen.values())


def _work_item_actions(item_id: int) -> list[dict]:
    with dm_ops.get_conn() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT action,actor_name,detail,created_at FROM ops_work_item_events "
            "WHERE work_item_id=? ORDER BY id DESC LIMIT 20", (int(item_id),)
        ).fetchall()]


def _decorate_work_item(conn, row: dict) -> dict:
    item = dict(row)
    try:
        item["payload"] = json.loads(str(item.get("payload") or "{}"))
    except (TypeError, ValueError):
        item["payload"] = {}
    item["actions"] = _work_item_actions(int(item["id"]))
    return item


def _work_item_or_404(item_id: int):
    with dm_ops.get_conn() as conn:
        row = conn.execute("SELECT * FROM ops_work_items WHERE id=?", (int(item_id),)).fetchone()
        if not row:
            return None, (jsonify({"code": 404, "msg": "工作项不存在", "data": None}), 404)
        return dict(row), None


def _log_work_event(conn, item_id: int, action: str, detail: str = "") -> None:
    actor = _actor()
    conn.execute(
        "INSERT INTO ops_work_item_events(work_item_id,action,actor_name,detail,created_at) "
        "VALUES (?,?,?,?,?)",
        (int(item_id), action, actor["name"], detail[:500], _now()),
    )


def _convert_comment(comment: dict, assign_to: str = "") -> dict:
    author = str(comment.get("author") or "匿名用户")
    seed = "|".join((
        str(comment.get("platform") or ""), str(comment.get("account") or ""), author,
    ))
    external_id = "comment-user-" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:20]
    source = str(comment.get("source_title") or "评论")
    content = str(comment.get("content") or "")
    item = {
        "platform": comment.get("platform") or "",
        "account": comment.get("account") or "",
        "external_user_id": external_id,
        "external_message_id": f"comment-{comment['id']}",
        "author": author,
        "nickname": author,
        "msg_type": "comment",
        "content": content,
        "source_content": source,
        "direction": "inbound",
        "status": "new",
        "intent": "high" if comment.get("intent_level") == "high" else "medium",
    }
    result = dm_ops.ingest_many([item], allow_auto_reply=False, force_draft=True)
    rows = result.get("items") or []
    contact_id = int((rows[0] if rows else {}).get("contact_id") or 0)
    if not contact_id:
        raise ValueError((rows[0] if rows else {}).get("error") or "评论转线索失败")
    owner_id, owner_name = _owner_for(assign_to)
    with dm_ops.get_conn() as conn:
        old = conn.execute("SELECT stage FROM dm_contacts WHERE id=?", (contact_id,)).fetchone()
        new_stage = "qualified" if comment.get("intent_level") == "high" else "engaged"
        conn.execute(
            "UPDATE dm_contacts SET stage=?,owner_user_id=?,owner_name=?,follow_up_status=?,"
            "next_follow_up_at=COALESCE(next_follow_up_at,?),notes=CASE WHEN notes='' THEN ? ELSE notes END,"
            "tags=?,updated_at=? WHERE id=?",
            (
                new_stage, owner_id, owner_name, "pending",
                (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"),
                f"评论转线索：{source}｜{content}",
                "评论商机,待私信", _now(), contact_id,
            ),
        )
        record_stage_change(
            conn, contact_id, str(old["stage"] if old else ""), new_stage,
            "评论转线索", _actor()["name"],
        )
        conn.execute(
            "UPDATE comment_items SET processing_status='converted',converted_contact_id=?,"
            "conversion_note=?,updated_at=? WHERE id=?",
            (contact_id, f"已转线索 #{contact_id}", _now(), int(comment["id"])),
        )
        conn.commit()
    return {"contactId": contact_id, "ownerName": owner_name, "stage": new_stage}


# ---------------------------------------------------------------- API

@bp.get("/api/v2/workspace/members")
def workspace_members():
    return jsonify({"code": 200, "msg": None, "data": _user_directory()}), 200


@bp.get("/api/v2/leads/workbench")
def leads_workbench():
    denied = access_scope.require_permission(runtime_config.PERM_MESSAGE_OPERATE)
    if denied is not None:
        return denied
    return jsonify({"code": 200, "msg": None, "data": _lead_workbench()}), 200


@bp.get("/api/v2/leads/<int:contact_id>/history")
def lead_history(contact_id: int):
    denied = access_scope.require_permission(runtime_config.PERM_MESSAGE_OPERATE)
    if denied is not None:
        return denied
    contact = _contact(contact_id)
    if not contact:
        return jsonify({"code": 404, "msg": "客户不存在", "data": None}), 404
    if not _in_scope(contact):
        return access_scope.forbidden("无权访问该客户")
    with dm_ops.get_conn() as conn:
        stages = [dict(row) for row in conn.execute(
            "SELECT * FROM lead_stage_history WHERE contact_id=? ORDER BY id DESC LIMIT 100",
            (contact_id,),
        ).fetchall()]
        followups = [dict(row) for row in conn.execute(
            "SELECT * FROM lead_follow_ups WHERE contact_id=? ORDER BY id DESC LIMIT 100",
            (contact_id,),
        ).fetchall()]
    return jsonify({"code": 200, "msg": None, "data": {"stages": stages, "followups": followups}}), 200


@bp.put("/api/v2/leads/<int:contact_id>/follow-up")
def lead_set_follow_up(contact_id: int):
    denied = access_scope.require_permission(runtime_config.PERM_MESSAGE_OPERATE)
    if denied is not None:
        return denied
    contact = _contact(contact_id)
    if not contact:
        return jsonify({"code": 404, "msg": "客户不存在", "data": None}), 404
    if not _in_scope(contact):
        return access_scope.forbidden("无权操作该客户")
    data = request.get_json(silent=True) or {}
    owner_id, owner_name = _owner_for(data.get("owner"))
    due = _norm_dt(data.get("nextFollowUpAt") or data.get("next_follow_up_at"))
    status = str(data.get("status") or ("pending" if due else "none"))
    if status not in {"none", "pending", "snoozed", "done"}:
        status = "pending"
    note = str(data.get("note") or "").strip()[:1000]
    actor = _actor()
    with dm_ops.get_conn() as conn:
        conn.execute(
            "UPDATE dm_contacts SET owner_user_id=?,owner_name=?,next_follow_up_at=?,"
            "follow_up_status=?,notes=CASE WHEN ?='' THEN notes ELSE ? END,updated_at=? WHERE id=?",
            (owner_id, owner_name, due or None, status, note, note, _now(), contact_id),
        )
        if due:
            conn.execute(
                "INSERT INTO lead_follow_ups(contact_id,owner_user_id,owner_name,due_at,status,note,"
                "created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (contact_id, owner_id, owner_name, due, status, note, actor["name"], _now(), _now()),
            )
        conn.commit()
    sync_work_items()
    return jsonify({"code": 200, "msg": "跟进计划已保存", "data": {
        "ownerName": owner_name, "nextFollowUpAt": due, "status": status,
    }}), 200


@bp.post("/api/v2/leads/<int:contact_id>/complete-follow-up")
def lead_complete_follow_up(contact_id: int):
    denied = access_scope.require_permission(runtime_config.PERM_MESSAGE_OPERATE)
    if denied is not None:
        return denied
    contact = _contact(contact_id)
    if not contact:
        return jsonify({"code": 404, "msg": "客户不存在", "data": None}), 404
    if not _in_scope(contact):
        return access_scope.forbidden("无权操作该客户")
    data = request.get_json(silent=True) or {}
    note = str(data.get("note") or "").strip()[:1000]
    actor = _actor()
    with dm_ops.get_conn() as conn:
        conn.execute(
            "UPDATE lead_follow_ups SET status='done',completed_at=?,note=CASE WHEN ?='' THEN note ELSE ? END,"
            "updated_at=? WHERE contact_id=? AND status IN ('pending','snoozed')",
            (_now(), note, note, _now(), contact_id),
        )
        conn.execute(
            "UPDATE dm_contacts SET follow_up_status='done',last_follow_up_at=?,notes=CASE WHEN ?='' THEN notes ELSE ? END,"
            "updated_at=? WHERE id=?",
            (_now(), note, note, _now(), contact_id),
        )
        key = f"lead-followup:{contact_id}"
        row = conn.execute("SELECT id FROM ops_work_items WHERE dedupe_key=?", (key,)).fetchone()
        if row:
            conn.execute(
                "UPDATE ops_work_items SET status='done',completed_at=?,completion_note=?,updated_at=? WHERE id=?",
                (_now(), note or f"{actor['name']} 完成跟进", _now(), int(row["id"])),
            )
            _log_work_event(conn, int(row["id"]), "complete", note or "完成线索跟进")
        conn.commit()
    return jsonify({"code": 200, "msg": "本次跟进已记录", "data": None}), 200


@bp.post("/api/v2/leads/<int:contact_id>/stage")
def lead_set_stage(contact_id: int):
    denied = access_scope.require_permission(runtime_config.PERM_MESSAGE_OPERATE)
    if denied is not None:
        return denied
    contact = _contact(contact_id)
    if not contact:
        return jsonify({"code": 404, "msg": "客户不存在", "data": None}), 404
    if not _in_scope(contact):
        return access_scope.forbidden("无权操作该客户")
    data = request.get_json(silent=True) or {}
    stage = str(data.get("stage") or "")
    if stage not in dm_ops.STAGES:
        return jsonify({"code": 400, "msg": "无效的跟进阶段", "data": None}), 400
    note = str(data.get("note") or "").strip()[:500]
    with dm_ops.get_conn() as conn:
        conn.execute(
            "UPDATE dm_contacts SET stage=?,updated_at=? WHERE id=?",
            (stage, _now(), contact_id),
        )
        record_stage_change(conn, contact_id, str(contact.get("stage") or ""), stage, note, _actor()["name"])
        conn.commit()
    return jsonify({"code": 200, "msg": "阶段已更新", "data": {"stage": stage, "label": dm_ops.STAGES[stage]}}), 200


@bp.get("/api/v2/workspace/items")
def work_items_list():
    denied = access_scope.require_any_permission(
        runtime_config.PERM_MESSAGE_OPERATE,
        runtime_config.PERM_PUBLISH_EXECUTE,
        runtime_config.PERM_REVIEW_DECIDE,
        runtime_config.PERM_CONTENT_EDIT,
    )
    if denied is not None:
        return denied
    sync_work_items()
    scope = str(request.args.get("scope") or "active").strip()
    item_type = str(request.args.get("type") or "").strip()
    actor = _actor()
    now = _now()
    clauses = []
    args: list[Any] = []
    allowed_types = []
    if access_scope.has_permission(runtime_config.PERM_MESSAGE_OPERATE):
        allowed_types.extend(["lead_followup", "message_reply", "comment_review"])
    if access_scope.has_permission(runtime_config.PERM_PUBLISH_EXECUTE):
        allowed_types.append("publish_failed")
    if access_scope.has_permission(runtime_config.PERM_REVIEW_DECIDE):
        allowed_types.append("review")
    if access_scope.has_permission(runtime_config.PERM_ACCOUNT_MANAGE):
        allowed_types.append("account_attention")
    if access_scope.current_identity() is not None:
        if not allowed_types:
            return jsonify({"code": 200, "msg": None, "data": {
                "items": [], "summary": {"total": 0, "overdue": 0, "mine": 0, "unassigned": 0, "done": 0},
            }}), 200
        clauses.append("item_type IN (" + ",".join("?" for _ in allowed_types) + ")")
        args.extend(allowed_types)
    if scope == "active":
        clauses.append("status IN ('open','claimed','snoozed')")
        clauses.append("(status<>'snoozed' OR COALESCE(snoozed_until,'')<=?)")
        args.append(now)
    elif scope == "mine":
        clauses.append("status IN ('open','claimed','snoozed')")
        clauses.append("(owner_user_id=? OR owner_name=?)")
        args.extend([actor["user_id"], actor["name"]])
    elif scope == "done":
        clauses.append("status='done'")
    if item_type:
        clauses.append("item_type=?")
        args.append(item_type)
    where = " AND ".join(clauses) or "1=1"
    with dm_ops.get_conn() as conn:
        rows = [dict(row) for row in conn.execute(
            f"SELECT * FROM ops_work_items WHERE {where} "
            "ORDER BY CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 ELSE 2 END, "
            "CASE WHEN due_at IS NULL THEN 1 ELSE 0 END,due_at,id DESC LIMIT 500",
            args,
        ).fetchall()]
        items = [_decorate_work_item(conn, row) for row in rows]
    summary = {
        "total": len(items),
        "overdue": sum(1 for item in items if item.get("due_at") and str(item["due_at"]) < now and item.get("status") != "done"),
        "mine": sum(1 for item in items if item.get("owner_user_id") == actor["user_id"] or item.get("owner_name") == actor["name"]),
        "unassigned": sum(1 for item in items if not item.get("owner_name")),
        "done": sum(1 for item in items if item.get("status") == "done"),
    }
    return jsonify({"code": 200, "msg": None, "data": {"items": items, "summary": summary}}), 200


@bp.post("/api/v2/workspace/items/<int:item_id>/claim")
def work_item_claim(item_id: int):
    denied = access_scope.require_any_permission(
        runtime_config.PERM_MESSAGE_OPERATE, runtime_config.PERM_PUBLISH_EXECUTE,
        runtime_config.PERM_REVIEW_DECIDE, runtime_config.PERM_CONTENT_EDIT,
    )
    if denied is not None:
        return denied
    row, error = _work_item_or_404(item_id)
    if error:
        return error
    actor = _actor()
    with dm_ops.get_conn() as conn:
        conn.execute(
            "UPDATE ops_work_items SET status='claimed',owner_user_id=?,owner_name=?,claimed_at=?,"
            "snoozed_until=NULL,updated_at=? WHERE id=?",
            (actor["user_id"], actor["name"], _now(), _now(), item_id),
        )
        _log_work_event(conn, item_id, "claim", f"{actor['name']} 认领")
        conn.commit()
    return jsonify({"code": 200, "msg": f"已认领给 {actor['name']}", "data": {"ownerName": actor["name"]}}), 200


@bp.post("/api/v2/workspace/items/<int:item_id>/assign")
def work_item_assign(item_id: int):
    denied = access_scope.require_any_permission(
        runtime_config.PERM_MESSAGE_OPERATE, runtime_config.PERM_PUBLISH_EXECUTE,
        runtime_config.PERM_REVIEW_DECIDE, runtime_config.PERM_CONTENT_EDIT,
    )
    if denied is not None:
        return denied
    row, error = _work_item_or_404(item_id)
    if error:
        return error
    data = request.get_json(silent=True) or {}
    owner_id, owner_name = _owner_for(data.get("owner"))
    if not owner_name:
        return jsonify({"code": 400, "msg": "请选择负责人", "data": None}), 400
    actor = _actor()
    with dm_ops.get_conn() as conn:
        conn.execute(
            "UPDATE ops_work_items SET status='claimed',owner_user_id=?,owner_name=?,claimed_at=?,"
            "snoozed_until=NULL,updated_at=? WHERE id=?",
            (owner_id, owner_name, _now(), _now(), item_id),
        )
        _log_work_event(conn, item_id, "assign", f"{actor['name']} 分配给 {owner_name}")
        conn.commit()
    return jsonify({"code": 200, "msg": f"已分配给 {owner_name}", "data": {"ownerName": owner_name}}), 200


@bp.post("/api/v2/workspace/items/<int:item_id>/snooze")
def work_item_snooze(item_id: int):
    denied = access_scope.require_any_permission(
        runtime_config.PERM_MESSAGE_OPERATE, runtime_config.PERM_PUBLISH_EXECUTE,
        runtime_config.PERM_REVIEW_DECIDE, runtime_config.PERM_CONTENT_EDIT,
    )
    if denied is not None:
        return denied
    row, error = _work_item_or_404(item_id)
    if error:
        return error
    data = request.get_json(silent=True) or {}
    until = _norm_dt(data.get("until"))
    if not until:
        return jsonify({"code": 400, "msg": "请选择稍后处理时间", "data": None}), 400
    with dm_ops.get_conn() as conn:
        conn.execute(
            "UPDATE ops_work_items SET status='snoozed',snoozed_until=?,updated_at=? WHERE id=?",
            (until, _now(), item_id),
        )
        _log_work_event(conn, item_id, "snooze", f"延后至 {until}")
        conn.commit()
    return jsonify({"code": 200, "msg": "已稍后处理", "data": {"snoozedUntil": until}}), 200


@bp.post("/api/v2/workspace/items/<int:item_id>/complete")
def work_item_complete(item_id: int):
    denied = access_scope.require_any_permission(
        runtime_config.PERM_MESSAGE_OPERATE, runtime_config.PERM_PUBLISH_EXECUTE,
        runtime_config.PERM_REVIEW_DECIDE, runtime_config.PERM_CONTENT_EDIT,
    )
    if denied is not None:
        return denied
    row, error = _work_item_or_404(item_id)
    if error:
        return error
    data = request.get_json(silent=True) or {}
    note = str(data.get("note") or "").strip()[:1000]
    actor = _actor()
    with dm_ops.get_conn() as conn:
        conn.execute(
            "UPDATE ops_work_items SET status='done',completed_at=?,completion_note=?,"
            "owner_user_id=CASE WHEN owner_user_id=0 THEN ? ELSE owner_user_id END,"
            "owner_name=CASE WHEN owner_name='' THEN ? ELSE owner_name END,updated_at=? WHERE id=?",
            (_now(), note, actor["user_id"], actor["name"], _now(), item_id),
        )
        _log_work_event(conn, item_id, "complete", note or "处理完成")
        conn.commit()
    return jsonify({"code": 200, "msg": "工作项已完成", "data": {"completionNote": note}}), 200


@bp.post("/api/v2/workspace/items/<int:item_id>/reopen")
def work_item_reopen(item_id: int):
    denied = access_scope.require_any_permission(
        runtime_config.PERM_MESSAGE_OPERATE, runtime_config.PERM_PUBLISH_EXECUTE,
        runtime_config.PERM_REVIEW_DECIDE, runtime_config.PERM_CONTENT_EDIT,
    )
    if denied is not None:
        return denied
    row, error = _work_item_or_404(item_id)
    if error:
        return error
    with dm_ops.get_conn() as conn:
        conn.execute(
            "UPDATE ops_work_items SET status='open',completed_at=NULL,completion_note='',updated_at=? WHERE id=?",
            (_now(), item_id),
        )
        _log_work_event(conn, item_id, "reopen", "重新打开")
        conn.commit()
    return jsonify({"code": 200, "msg": "工作项已重新打开", "data": None}), 200


@bp.post("/comments/<int:comment_id>/convert-to-lead")
def comment_convert_to_lead(comment_id: int):
    denied = access_scope.require_permission(runtime_config.PERM_MESSAGE_OPERATE)
    if denied is not None:
        return denied
    with dm_ops.get_conn() as conn:
        row = conn.execute("SELECT * FROM comment_items WHERE id=?", (comment_id,)).fetchone()
        if not row:
            return jsonify({"code": 404, "msg": "评论不存在", "data": None}), 404
        comment = dict(row)
        comment.update(classify_comment(comment.get("content") or ""))
    if not access_scope.account_in_scope(
        account_id=comment.get("account_id"), account_name=comment.get("account"),
    ):
        return access_scope.forbidden("无权操作该账号下的评论")
    data = request.get_json(silent=True) or {}
    try:
        result = _convert_comment(comment, str(data.get("owner") or _actor()["username"]))
    except Exception as exc:
        logger.warning("评论转线索失败: {}", exc)
        return jsonify({"code": 400, "msg": f"评论转线索失败：{str(exc)[:200]}", "data": None}), 400
    return jsonify({"code": 200, "msg": "已转为线索并安排 2 小时内跟进", "data": result}), 200


@bp.post("/comments/batch")
def comments_batch():
    denied = access_scope.require_permission(runtime_config.PERM_MESSAGE_OPERATE)
    if denied is not None:
        return denied
    data = request.get_json(silent=True) or {}
    ids = []
    for value in data.get("ids") or []:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    ids = list(dict.fromkeys(ids))[:200]
    action = str(data.get("action") or "").strip()
    if not ids:
        return jsonify({"code": 400, "msg": "请选择评论", "data": None}), 400
    if action not in {"reply", "like", "mark_handled", "convert_to_lead"}:
        return jsonify({"code": 400, "msg": "不支持的批量操作", "data": None}), 400
    results = []
    succeeded = 0
    template = str(data.get("text") or "")
    if action == "reply" and not template.strip():
        return jsonify({"code": 400, "msg": "批量回复内容不能为空", "data": None}), 400
    with dm_ops.get_conn() as conn:
        rows = {int(row["id"]): dict(row) for row in conn.execute(
            f"SELECT * FROM comment_items WHERE id IN ({','.join('?' for _ in ids)})", ids
        ).fetchall()}
    for comment_id in ids:
        comment = rows.get(comment_id)
        if not comment:
            results.append({"id": comment_id, "ok": False, "msg": "评论不存在"})
            continue
        if not access_scope.account_in_scope(
            account_id=comment.get("account_id"), account_name=comment.get("account"),
        ):
            results.append({"id": comment_id, "ok": False, "msg": "无权操作"})
            continue
        try:
            if action == "convert_to_lead":
                result = _convert_comment(comment, str(data.get("owner") or _actor()["username"]))
                results.append({"id": comment_id, "ok": True, "data": result})
            elif action == "mark_handled":
                with dm_ops.get_conn() as conn:
                    conn.execute(
                        "UPDATE comment_items SET processing_status='handled',updated_at=? WHERE id=?",
                        (_now(), comment_id),
                    )
                    conn.commit()
                results.append({"id": comment_id, "ok": True})
            else:
                import sau_backend

                text = template.replace("{author}", str(comment.get("author") or "朋友"))
                response = sau_backend._apply_comment_action(
                    comment_id, "reply" if action == "reply" else ("like" if data.get("liked", True) else "unlike"),
                    text if action == "reply" else "",
                )
                payload = response[0].get_json(silent=True) or {}
                ok = int(response[1]) < 300
                results.append({"id": comment_id, "ok": ok, "msg": payload.get("msg") or ""})
                if not ok:
                    continue
            succeeded += 1
        except Exception as exc:
            results.append({"id": comment_id, "ok": False, "msg": str(exc)[:200]})
    return jsonify({"code": 200, "msg": f"已完成 {succeeded}/{len(ids)} 条", "data": {
        "succeeded": succeeded, "failed": len(ids) - succeeded, "results": results,
    }}), 200


def register(app) -> None:
    ensure_schema()
    app.register_blueprint(bp)
