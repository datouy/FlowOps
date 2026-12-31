# -*- coding: utf-8 -*-
"""统一私信工作台：联系人聚合、自动回复、线索沉淀与 Webhook 接入。"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import re
import shutil
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from flask import Blueprint, Response, jsonify, request

from conf import BASE_DIR
import access_scope
import ai_content
import ops_schema
import runtime_config
import task_jobs
from db_utils import (
    apply_migrations, backup as db_backup, checkpoint as db_checkpoint,
    connect, integrity_ok, stats as db_stats,
)
from utils.log import logger
from utils.pagination import page_args, page_meta

bp = Blueprint("dm_ops", __name__)
DB = Path(BASE_DIR / "db" / "ops_center.db")
ACCOUNT_DB = Path(BASE_DIR / "db" / "database.db")
BACKUP_DIR = Path(BASE_DIR / "db" / "backups")
BACKUP_KEEP = 7
MAX_CHANNELS_MEDIA_REPLY_BYTES = 25 * 1024 * 1024
MAX_XHS_IMAGE_REPLY_BYTES = 10 * 1024 * 1024
MAX_XHS_VIDEO_REPLY_BYTES = 100 * 1024 * 1024
MAX_MEDIA_REPLY_BYTES = MAX_XHS_VIDEO_REPLY_BYTES
MAX_INBOUND_BYTES = 2 * 1024 * 1024
MAX_INBOUND_ITEMS = 200
INBOUND_RATE_LIMIT = 300
INBOUND_RATE_WINDOW = 60
HUB_SIGNATURE_WINDOW = 300
IMAGE_REPLY_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
VIDEO_REPLY_SUFFIXES = {".mp4", ".mov", ".m4v"}
ACCOUNT_PLATFORM_NAMES = {
    1: "小红书", 2: "视频号", 3: "抖音", 4: "快手", 5: "微博", 6: "百家号",
}
DEMO_ACCOUNT_PAIRS = (
    ("抖音", "云策旅行社·抖音"),
    ("小红书", "云策旅行社·小红书"),
    ("视频号", "云策旅行社·视频号"),
)

SEGMENTS = {"general": "通用", "new": "新客户", "interested": "意向客户", "existing": "老客户", "unknown": "未分类"}
STAGES = {
    "new": "新咨询", "engaged": "已互动", "qualified": "已留资",
    "contacted": "已联系", "converted": "已成交", "lost": "已流失",
}
PLATFORM_GREETINGS = {
    "抖音": "宝子，", "快手": "老铁，", "视频号": "你好，",
    "小红书": "姐妹，", "微博": "你好，", "百家号": "你好，",
}
PLATFORM_STYLES = {
    "抖音": "短句、直接、有情绪，但不要夸张承诺",
    "快手": "实在、大白话、讲性价比，不端着",
    "视频号": "像靠谱朋友或儿女一样说话，慢一点、暖一点",
    "小红书": "像过来人分享攻略，实用、有细节、少硬广",
    "微博": "简洁、真诚、信息明确",
    "百家号": "稳重、清楚、避免营销腔",
}
AUTHORITATIVE_PLATFORM_TIME_SOURCES = {
    "douyin_im", "douyin_im_history", "xiaohongshu_api", "channels_api",
}
MESSAGE_PROTOCOL_LABELS = {
    "BRAND_APPRAISE_CARD": "[品牌合作卡片]",
    "TRADE_BUSINESS_CARD": "[交易卡片]",
}

HIGH_INTENT_WORDS = [
    "价格", "多少钱", "报价", "费用", "购买", "下单", "预约", "咨询", "联系", "电话",
    "优惠", "库存", "名额", "方案", "合同", "发票", "合作", "怎么买", "地址", "营业时间",
]
MEDIUM_INTENT_WORDS = [
    "了解", "推荐", "怎么样", "效果", "评价", "使用", "服务", "产品", "适合", "区别",
    "功能", "规格", "发货", "售后", "详情", "资料",
]
STOP_WORDS_DEFAULT = "人工,转人工,投诉,退款"

DEFAULT_SETTINGS = {
    "enabled": 1, "working_start": "08:00", "working_end": "23:00",
    "weekdays": "1,2,3,4,5,6,7", "cooldown_minutes": 30, "max_per_day": 3,
    "reply_comments": 0, "ai_fallback": 0, "ai_max_per_day": 50, "outbound_webhook": "",
    "inbound_secret": "", "stop_keywords": STOP_WORDS_DEFAULT,
}


def _message_sort_time_sql(alias: str = "") -> str:
    prefix = f"{alias}." if alias else ""
    return (
        f"COALESCE(NULLIF({prefix}sort_at,''),NULLIF({prefix}sent_at,''),"
        f"NULLIF({prefix}created_at,''),NULLIF({prefix}legacy_created_at,''))"
    )


def _message_sort_order_sql(alias: str = "") -> str:
    prefix = f"{alias}." if alias else ""
    return f"COALESCE({prefix}sort_order,0)"


def get_conn():
    return connect(DB, timeout=30)


def active_account_pairs() -> list[tuple[str, str]]:
    """Return platform/account pairs that are currently logged in."""
    if not ACCOUNT_DB.is_file():
        return list(DEMO_ACCOUNT_PAIRS) if runtime_config.DEMO_MODE else []
    try:
        with connect(ACCOUNT_DB, timeout=10) as c:
            rows = c.execute(
                "SELECT type, userName FROM user_info WHERE status=1"
            ).fetchall()
    except Exception:
        return list(DEMO_ACCOUNT_PAIRS) if runtime_config.DEMO_MODE else []
    pairs = {
        (ACCOUNT_PLATFORM_NAMES.get(int(row["type"]), ""), str(row["userName"] or "").strip())
        for row in rows
    }
    result = sorted((platform, account) for platform, account in pairs if platform and account)
    if not result and runtime_config.DEMO_MODE:
        return list(DEMO_ACCOUNT_PAIRS)
    try:
        import access_scope
        # 多人协作：私信会话、统计、导出都基于这里的账号对，
        # 因此过滤一次即可让下游查询天然只覆盖令牌范围内的账号。
        result = access_scope.filter_account_pairs(result)
    except Exception:
        pass
    return result


def account_scope_sql(platform_col: str = "platform",
                      account_col: str = "account") -> tuple[str, list]:
    """Build a parameterized SQL fragment for currently logged-in accounts."""
    pairs = active_account_pairs()
    if not pairs:
        return " AND 0=1", []
    clauses = [f"({platform_col}=? AND {account_col}=?)" for _ in pairs]
    args = [value for pair in pairs for value in pair]
    return " AND (" + " OR ".join(clauses) + ")", args


def is_active_account_contact(contact: dict) -> bool:
    platform = str(contact.get("platform") or "").strip()
    account = str(contact.get("account") or "").strip()
    return bool(platform and account and (platform, account) in active_account_pairs())


def contact_out_of_scope(contact: dict) -> bool:
    """会话所属账号是否在当前令牌的账号范围之外。

    私信表里用 ``(platform, account)`` 标识发信账号，账号名与账号表里的
    ``userName`` 对应。范围外的账号既不能看也不能改——但也不能静默当成
    "会话不存在"，否则前端会误以为是消息被删了。
    """
    platform = str(contact.get("platform") or "").strip()
    account = str(contact.get("account") or "").strip()
    if not platform or not account:
        return False
    try:
        import access_scope
    except Exception:
        return False
    try:
        if not access_scope.has_permission(runtime_config.PERM_MESSAGE_OPERATE):
            return True
        if access_scope.unrestricted():
            return False
        return not access_scope.dm_account_in_scope(platform, account)
    except Exception:
        return False


def _guard_contact(contact: dict):
    """范围外的会话返回 403 响应；范围内返回 None。"""
    if not contact_out_of_scope(contact):
        return None
    return jsonify({
        "code": 403,
        "data": None,
        "msg": "无权访问该会话：所属账号不在你的账号范围内",
    }), 403


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _visible_message_sql(message_alias: str, contact_alias: str = "") -> str:
    """Keep every received DM in conversation queries.

    Douyin video/share cards used to be hidden here because only an
    unrenderable placeholder was stored. Media cards and their cached covers
    are now first-class conversation messages, so filtering them makes valid
    customer messages disappear from the inbox.
    """
    message = f"{message_alias}." if message_alias else ""
    provider_data = f"COALESCE({message}provider_data,'')"
    return f"""NOT (
        {message}direction='outbound' AND (
            {provider_data} LIKE '%"legacy_duplicate": true%'
            OR {provider_data} LIKE '%"legacy_duplicate":true%'
        )
    )"""


def _friendly_delivery_reason(value) -> str:
    """Hide raw platform JSON from the conversation UI."""
    reason = _clean(value, 500)
    marker = "抖音拒绝发送："
    if not reason.startswith(marker):
        return reason
    raw = reason[len(marker):].strip()
    if not raw.startswith("{"):
        return reason
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return reason
    if not isinstance(payload, dict):
        return reason
    try:
        code = int(payload.get("status_code") or 0)
    except (TypeError, ValueError):
        code = 0
    if code == 8610:
        # 8610 是"会话级"限制，不是账号失效：多为对方未回关/未回复过你、
        # 陌生私信额度用满、或账号权重不足。同一条重试没有意义，所以文案
        # 直接给可执行的下一步，而不是让用户"稍后重试"。
        return (
            "抖音拒绝发送：平台暂不允许给该用户发私信（8610）。"
            "常见原因：对方未回关或没回复过你、陌生私信额度已用满、账号权重不足。"
            "需等对方先回复，重复重试同一条无效"
        )
    if code:
        return f"抖音拒绝发送：平台拒绝发送（错误码 {code}）"
    return reason


def _table_columns(c, table: str) -> set:
    return {row["name"] for row in c.execute(f"PRAGMA table_info({table})").fetchall()}


def _ensure_column(c, table: str, name: str, ddl: str):
    if name not in _table_columns(c, table):
        c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _initialize_schema(c):
    # messages / message_templates 的 DDL 统一放在 ops_schema，
    # 避免 ops_center 和 dm_ops 各写一份、导入顺序决定表结构。
    ops_schema.ensure_core_schema(c)
    c.execute("""CREATE TABLE IF NOT EXISTS dm_contacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        platform TEXT NOT NULL DEFAULT '', account TEXT NOT NULL DEFAULT '',
        external_user_id TEXT NOT NULL DEFAULT '', nickname TEXT DEFAULT '',
        is_group INTEGER DEFAULT 0,
        segment TEXT DEFAULT 'unknown', intent TEXT DEFAULT 'low',
        stage TEXT DEFAULT 'new', source_content TEXT DEFAULT '',
        contact_info TEXT DEFAULT '', traveler_count INTEGER DEFAULT 0,
        origin TEXT DEFAULT '', travel_date TEXT DEFAULT '', notes TEXT DEFAULT '',
        company_name TEXT DEFAULT '', budget TEXT DEFAULT '',
        tags TEXT DEFAULT '', auto_reply_enabled INTEGER DEFAULT 1,
        first_seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        last_message_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        last_inbound_at DATETIME, created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        unread_count INTEGER DEFAULT 0,
        message_count INTEGER DEFAULT 0,
        pending_delivery INTEGER DEFAULT 0,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(platform, account, external_user_id))""")
    c.execute("""CREATE TABLE IF NOT EXISTS dm_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, enabled INTEGER DEFAULT 1,
        platform TEXT DEFAULT '', segment TEXT DEFAULT '',
        keywords TEXT DEFAULT '', match_type TEXT DEFAULT 'any',
        priority INTEGER DEFAULT 10, reply_mode TEXT DEFAULT 'template',
        ai_prompt TEXT DEFAULT '', reply_template TEXT NOT NULL,
        cooldown_minutes INTEGER DEFAULT 0, once_per_contact INTEGER DEFAULT 0,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)""")
    c.execute("""CREATE TABLE IF NOT EXISTS dm_settings (
        id INTEGER PRIMARY KEY CHECK (id=1),
        enabled INTEGER DEFAULT 1, working_start TEXT DEFAULT '08:00',
        working_end TEXT DEFAULT '23:00', weekdays TEXT DEFAULT '1,2,3,4,5,6,7',
        cooldown_minutes INTEGER DEFAULT 30, max_per_day INTEGER DEFAULT 3,
        reply_comments INTEGER DEFAULT 0, ai_fallback INTEGER DEFAULT 0,
        ai_max_per_day INTEGER DEFAULT 50,
        outbound_webhook TEXT DEFAULT '', inbound_secret TEXT DEFAULT '',
        stop_keywords TEXT DEFAULT '', created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)""")
    c.execute("""CREATE TABLE IF NOT EXISTS dm_reply_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        contact_id INTEGER, inbound_message_id INTEGER,
        outbound_message_id INTEGER, rule_id INTEGER,
        status TEXT DEFAULT '', reason TEXT DEFAULT '', reply_text TEXT DEFAULT '',
        ai_used INTEGER DEFAULT 0,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP)""")
    c.execute("""CREATE TABLE IF NOT EXISTS dm_meta (
        key TEXT PRIMARY KEY, value TEXT DEFAULT '')""")

    for name, ddl in (
        ("contact_id", "INTEGER"), ("external_user_id", "TEXT DEFAULT ''"),
        ("external_message_id", "TEXT DEFAULT ''"), ("direction", "TEXT DEFAULT 'inbound'"),
        ("delivery_status", "TEXT DEFAULT 'received'"), ("auto_reply_status", "TEXT DEFAULT ''"),
        ("matched_rule_id", "INTEGER"),
        ("sent_at", "DATETIME"), ("ingested_at", "DATETIME"),
        ("legacy_created_at", "DATETIME"),
        ("time_source", "TEXT DEFAULT ''"),
        ("sort_at", "DATETIME"), ("sort_order", "INTEGER DEFAULT 0"),
        ("order_source", "TEXT DEFAULT ''"),
        ("raw_conversation_id", "TEXT DEFAULT ''"),
        ("conversation_type", "INTEGER DEFAULT 0"),
        ("conversation_short_id", "TEXT DEFAULT ''"),
        ("platform_sequence", "TEXT DEFAULT ''"),
        ("client_message_id", "TEXT DEFAULT ''"),
        ("provider_data", "TEXT DEFAULT ''"),
        ("media_type", "TEXT DEFAULT ''"), ("media_url", "TEXT DEFAULT ''"),
        ("media_thumb_url", "TEXT DEFAULT ''"), ("media_path", "TEXT DEFAULT ''"),
        ("media_thumb_path", "TEXT DEFAULT ''"),
    ):
        _ensure_column(c, "messages", name, ddl)
    for name, ddl in (
        ("segment", "TEXT DEFAULT ''"), ("category", "TEXT DEFAULT ''"),
        ("platform", "TEXT DEFAULT ''"),
    ):
        _ensure_column(c, "message_templates", name, ddl)
    for name, ddl in (
        ("company_name", "TEXT DEFAULT ''"), ("budget", "TEXT DEFAULT ''"),
        ("is_group", "INTEGER DEFAULT 0"),
        ("account_deleted", "INTEGER DEFAULT 0"),
        ("external_conversation_id", "TEXT DEFAULT ''"),
        ("conversation_type", "INTEGER DEFAULT 0"),
        ("conversation_short_id", "TEXT DEFAULT ''"),
        ("peer_user_id", "TEXT DEFAULT ''"),
        ("last_sort_at", "DATETIME"),
        ("last_sort_order", "INTEGER DEFAULT 0"),
    ):
        _ensure_column(c, "dm_contacts", name, ddl)
    for name, ddl in (
        ("reply_mode", "TEXT DEFAULT 'template'"), ("ai_prompt", "TEXT DEFAULT ''"),
    ):
        _ensure_column(c, "dm_rules", name, ddl)
    _ensure_column(c, "dm_settings", "ai_max_per_day", "INTEGER DEFAULT 50")
    _ensure_column(c, "dm_reply_logs", "ai_used", "INTEGER DEFAULT 0")

    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_status ON messages(status)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_intent ON messages(intent)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_contact ON messages(contact_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_messages_external ON messages(platform, account, external_message_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_dm_contacts_last ON dm_contacts(last_message_at)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_dm_contacts_segment ON dm_contacts(segment)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_dm_logs_contact ON dm_reply_logs(contact_id)")

    _seed_defaults(c)


def _migrate_message_counters(c):
    for name, ddl in (
        ("unread_count", "INTEGER DEFAULT 0"),
        ("message_count", "INTEGER DEFAULT 0"),
        ("pending_delivery", "INTEGER DEFAULT 0"),
    ):
        _ensure_column(c, "dm_contacts", name, ddl)
    c.execute("""UPDATE dm_contacts SET
        unread_count=(SELECT COUNT(*) FROM messages x
            WHERE x.contact_id=dm_contacts.id AND x.direction='inbound' AND x.status='new'),
        message_count=(SELECT COUNT(*) FROM messages x
            WHERE x.contact_id=dm_contacts.id),
        pending_delivery=(SELECT COUNT(*) FROM messages x
            WHERE x.contact_id=dm_contacts.id AND x.direction='outbound'
              AND x.delivery_status='ready')""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS trg_messages_count_insert
        AFTER INSERT ON messages WHEN NEW.contact_id IS NOT NULL
        BEGIN
            UPDATE dm_contacts SET
                message_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=NEW.contact_id),
                unread_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=NEW.contact_id
                    AND x.direction='inbound' AND x.status='new'),
                pending_delivery=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=NEW.contact_id
                    AND x.direction='outbound' AND x.delivery_status='ready')
            WHERE id=NEW.contact_id;
        END""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS trg_messages_count_update
        AFTER UPDATE OF contact_id,status,direction,delivery_status ON messages
        BEGIN
            UPDATE dm_contacts SET
                message_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=OLD.contact_id),
                unread_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=OLD.contact_id
                    AND x.direction='inbound' AND x.status='new'),
                pending_delivery=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=OLD.contact_id
                    AND x.direction='outbound' AND x.delivery_status='ready')
            WHERE id=OLD.contact_id AND OLD.contact_id IS NOT NEW.contact_id;
            UPDATE dm_contacts SET
                message_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=NEW.contact_id),
                unread_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=NEW.contact_id
                    AND x.direction='inbound' AND x.status='new'),
                pending_delivery=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=NEW.contact_id
                    AND x.direction='outbound' AND x.delivery_status='ready')
            WHERE id=NEW.contact_id;
        END""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS trg_messages_count_delete
        AFTER DELETE ON messages WHEN OLD.contact_id IS NOT NULL
        BEGIN
            UPDATE dm_contacts SET
                message_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=OLD.contact_id),
                unread_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=OLD.contact_id
                    AND x.direction='inbound' AND x.status='new'),
                pending_delivery=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=OLD.contact_id
                    AND x.direction='outbound' AND x.delivery_status='ready')
            WHERE id=OLD.contact_id;
        END""")


def _migrate_ai_reply(c):
    for name, ddl in (
        ("reply_mode", "TEXT DEFAULT 'template'"), ("ai_prompt", "TEXT DEFAULT ''"),
    ):
        _ensure_column(c, "dm_rules", name, ddl)
    _ensure_column(c, "dm_settings", "ai_max_per_day", "INTEGER DEFAULT 50")
    _ensure_column(c, "dm_reply_logs", "ai_used", "INTEGER DEFAULT 0")


def _migrate_perf_indexes(c):
    c.execute("""CREATE INDEX IF NOT EXISTS idx_messages_contact_dir_status
        ON messages(contact_id, direction, status)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_messages_contact_dir_delivery
        ON messages(contact_id, direction, delivery_status)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_dm_reply_logs_contact_time
        ON dm_reply_logs(contact_id, created_at)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_dm_reply_logs_ai_time
        ON dm_reply_logs(ai_used, created_at)""")


def _migrate_time_indexes(c):
    """给"按会话取最新消息 / 按时间倒序取消息"补上复合索引。

    会话列表和详情页都要按 ``(contact_id, created_at)`` 取该会话的最新一条
    消息（``ORDER BY created_at DESC LIMIT 1``）。之前这个查询只能靠
    ``idx_messages_contact_dir_status`` 之类的索引再回表排序，
    消息量上万后明显变慢。

    补上 ``(contact_id, created_at DESC, id DESC)`` 之后，索引本身就是
    有序的，可以直接定位到最新一条，不用排序。
    """
    c.execute("""CREATE INDEX IF NOT EXISTS idx_messages_contact_created
        ON messages(contact_id, created_at DESC, id DESC)""")
    # 会话列表按最近互动时间排序
    c.execute("""CREATE INDEX IF NOT EXISTS idx_dm_contacts_last_activity
        ON dm_contacts(last_message_at DESC, id DESC)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_dm_contacts_account_scope
        ON dm_contacts(platform, account, id)""")
    # 消息去重：按 (platform, account, external_message_id) 查重
    c.execute("""CREATE INDEX IF NOT EXISTS idx_messages_external_dedup
        ON messages(platform, account, external_message_id)""")
    # 按时间范围统计（今日私信、今日自动回复等）需要能走时间索引
    c.execute("""CREATE INDEX IF NOT EXISTS idx_messages_created
        ON messages(created_at)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_messages_dir_created
        ON messages(direction, created_at)""")


def _migrate_message_media(c):
    for name, ddl in (
        ("media_type", "TEXT DEFAULT ''"), ("media_url", "TEXT DEFAULT ''"),
        ("media_thumb_url", "TEXT DEFAULT ''"), ("media_path", "TEXT DEFAULT ''"),
        ("media_thumb_path", "TEXT DEFAULT ''"),
    ):
        _ensure_column(c, "messages", name, ddl)


def _migrate_group_metadata(c):
    """旧库补群聊标记，并触发一次会话重新扫描以回填真实群聊类型。"""
    _ensure_column(c, "dm_contacts", "is_group", "INTEGER DEFAULT 0")
    c.execute("DELETE FROM dm_meta WHERE key LIKE 'douyin_history%'")


def _migrate_message_times(c):
    """重扫一次抖音历史，并把会话摘要时间重新按已落库消息计算。"""
    c.execute("DELETE FROM dm_meta WHERE key LIKE 'douyin_history%'")
    c.execute("""UPDATE dm_contacts SET
        first_seen_at=COALESCE((SELECT MIN(x.created_at) FROM messages x
            WHERE x.contact_id=dm_contacts.id), first_seen_at),
        last_message_at=COALESCE((SELECT MAX(x.created_at) FROM messages x
            WHERE x.contact_id=dm_contacts.id), last_message_at),
        last_inbound_at=COALESCE((SELECT MAX(x.created_at) FROM messages x
            WHERE x.contact_id=dm_contacts.id AND x.direction='inbound'), last_inbound_at)
        WHERE EXISTS (SELECT 1 FROM messages x WHERE x.contact_id=dm_contacts.id)""")


def _migrate_message_clock_fields(c):
    """Separate platform send time from local ingestion time.

    Older versions stored the platform timestamp in ``created_at`` because that
    was the only clock column available.  Preserve that value as ``sent_at``
    for existing rows, but mark the source as legacy.  New writes populate
    ``ingested_at`` explicitly and leave ``created_at`` as the row insertion
    time.  We intentionally leave legacy ``ingested_at`` empty: the old value
    cannot tell us when the row was actually inserted.
    """
    for name, ddl in (
        ("sent_at", "DATETIME"),
        ("ingested_at", "DATETIME"),
        ("legacy_created_at", "DATETIME"),
        ("time_source", "TEXT DEFAULT ''"),
    ):
        _ensure_column(c, "messages", name, ddl)

    c.execute("""UPDATE messages SET sent_at=created_at
        WHERE sent_at IS NULL AND created_at IS NOT NULL""")
    c.execute("""UPDATE messages SET time_source=CASE
        WHEN external_message_id LIKE 'dy-im-%'
          OR source_content LIKE '%IM接口%' THEN 'douyin_im_legacy'
        WHEN external_message_id LIKE 'dy-sync-%'
          OR source_content LIKE '抖音创作者中心%' THEN 'douyin_dom_legacy'
        WHEN direction='outbound' AND COALESCE(external_message_id,'')=''
          THEN 'local_reply_legacy'
        ELSE 'legacy'
        END
        WHERE COALESCE(time_source,'')=''""")
    c.execute("""UPDATE dm_contacts SET
        first_seen_at=COALESCE((SELECT MIN(COALESCE(x.sent_at,x.created_at))
            FROM messages x WHERE x.contact_id=dm_contacts.id), first_seen_at),
        last_message_at=(SELECT MAX(COALESCE(x.sent_at,x.created_at))
            FROM messages x WHERE x.contact_id=dm_contacts.id),
        last_inbound_at=(SELECT MAX(COALESCE(x.sent_at,x.created_at))
            FROM messages x WHERE x.contact_id=dm_contacts.id AND x.direction='inbound')
        WHERE EXISTS (SELECT 1 FROM messages x WHERE x.contact_id=dm_contacts.id)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_messages_contact_sent
        ON messages(contact_id, sent_at DESC, id DESC)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_messages_sent
        ON messages(sent_at)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_messages_dir_sent
        ON messages(direction, sent_at)""")


def _separate_legacy_clock_fields(c):
    """Keep the old ambiguous clock value out of the canonical clock fields."""
    _ensure_column(c, "messages", "legacy_created_at", "DATETIME")
    c.execute("""UPDATE messages SET legacy_created_at=created_at
        WHERE ingested_at IS NULL AND legacy_created_at IS NULL
          AND created_at IS NOT NULL""")
    c.execute("""UPDATE messages SET created_at=NULL
        WHERE ingested_at IS NULL AND legacy_created_at IS NOT NULL""")


def _migrate_message_order_and_delivery(c):
    """Add an order key independent from the optional display timestamp."""
    for name, ddl in (
        ("sort_at", "DATETIME"),
        ("sort_order", "INTEGER DEFAULT 0"),
        ("order_source", "TEXT DEFAULT ''"),
        ("raw_conversation_id", "TEXT DEFAULT ''"),
        ("conversation_type", "INTEGER DEFAULT 0"),
        ("conversation_short_id", "TEXT DEFAULT ''"),
        ("platform_sequence", "TEXT DEFAULT ''"),
        ("client_message_id", "TEXT DEFAULT ''"),
        ("provider_data", "TEXT DEFAULT ''"),
    ):
        _ensure_column(c, "messages", name, ddl)
    for name, ddl in (
        ("external_conversation_id", "TEXT DEFAULT ''"),
        ("conversation_type", "INTEGER DEFAULT 0"),
        ("conversation_short_id", "TEXT DEFAULT ''"),
        ("peer_user_id", "TEXT DEFAULT ''"),
        ("last_sort_at", "DATETIME"),
        ("last_sort_order", "INTEGER DEFAULT 0"),
    ):
        _ensure_column(c, "dm_contacts", name, ddl)

    c.execute("""UPDATE messages SET sort_order=id
        WHERE sort_order IS NULL OR sort_order=0""")
    c.execute("""UPDATE messages SET sort_at=sent_at
        WHERE sort_at IS NULL AND sent_at IS NOT NULL""")
    c.execute("""UPDATE messages SET sort_at=COALESCE(ingested_at,created_at,legacy_created_at)
        WHERE sort_at IS NULL AND direction='outbound'""")
    c.execute("""UPDATE messages SET order_source=CASE
        WHEN sent_at IS NOT NULL THEN 'sent_at'
        WHEN direction='outbound' THEN 'local_outbox'
        ELSE 'legacy_order'
        END
        WHERE COALESCE(order_source,'')=''""")
    c.execute("""UPDATE dm_contacts SET
        last_sort_at=COALESCE(last_sort_at,last_message_at),
        last_sort_order=COALESCE(NULLIF(last_sort_order,0),id)
        WHERE last_sort_at IS NULL OR COALESCE(last_sort_order,0)=0""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_messages_contact_sort
        ON messages(contact_id, sort_at DESC, sort_order DESC, id DESC)""")
    c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_client_message_id
        ON messages(client_message_id) WHERE COALESCE(client_message_id,'')<>''""")




def _migrate_douyin_video_cover_paths(c):
    """Move legacy video-cover images from the video slot into the cover slot."""
    c.execute("""UPDATE messages
        SET media_thumb_path=media_path,media_path=''
        WHERE platform='抖音' AND LOWER(COALESCE(media_type,''))='video'
          AND COALESCE(media_path,'')<>''
          AND COALESCE(media_thumb_path,'')=''
          AND (
              LOWER(media_path) LIKE '%.jpg'
              OR LOWER(media_path) LIKE '%.jpeg'
              OR LOWER(media_path) LIKE '%.png'
              OR LOWER(media_path) LIKE '%.webp'
              OR LOWER(media_path) LIKE '%.gif'
              OR LOWER(media_path) LIKE '%.bmp'
              OR LOWER(media_path) LIKE '%.avif'
          )""")


def _migrate_reply_status_indexes(c):
    """给 dm_reply_logs 的状态统计补复合索引。"""
    c.execute("""CREATE INDEX IF NOT EXISTS idx_dm_reply_logs_status_time
        ON dm_reply_logs(status, created_at)""")
    c.execute("""CREATE INDEX IF NOT EXISTS idx_dm_reply_logs_status_contact
        ON dm_reply_logs(status, contact_id)""")


def _migrate_p0_workspace(c):
    """P0 lead ownership, reminders and append-only stage history."""
    for name, ddl in (
        ("owner_user_id", "INTEGER DEFAULT 0"),
        ("owner_name", "TEXT DEFAULT ''"),
        ("next_follow_up_at", "DATETIME"),
        ("follow_up_status", "TEXT DEFAULT 'none'"),
        ("last_follow_up_at", "DATETIME"),
    ):
        _ensure_column(c, "dm_contacts", name, ddl)
    c.execute("""CREATE TABLE IF NOT EXISTS lead_stage_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        contact_id INTEGER NOT NULL,
        from_stage TEXT DEFAULT '',
        to_stage TEXT NOT NULL,
        note TEXT DEFAULT '',
        actor_name TEXT DEFAULT '',
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP)""")
    c.execute("""CREATE TABLE IF NOT EXISTS lead_follow_ups (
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
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP)""")
    c.execute("CREATE INDEX IF NOT EXISTS idx_lead_follow_due ON dm_contacts(follow_up_status,next_follow_up_at)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_lead_owner ON dm_contacts(owner_user_id,owner_name)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_lead_stage_history_contact ON lead_stage_history(contact_id,created_at)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_lead_followups_contact ON lead_follow_ups(contact_id,created_at)")


def _record_stage_change(c, contact_id: int, from_stage: str, to_stage: str,
                         note: str = "", actor_name: str = "system") -> None:
    if str(from_stage or "") == str(to_stage or ""):
        return
    c.execute(
        "INSERT INTO lead_stage_history(contact_id,from_stage,to_stage,note,actor_name,created_at) "
        "VALUES (?,?,?,?,?,?)",
        (int(contact_id), str(from_stage or ""), str(to_stage or ""),
         _clean(note, 500), _clean(actor_name, 80) or "system", _now()),
    )

def init_db():
    with get_conn() as c:
        apply_migrations(c, "dm_ops", {
            1: _initialize_schema,
            2: _migrate_message_counters,
            3: _migrate_ai_reply,
            4: _migrate_perf_indexes,
            5: _merge_douyin_contacts,
            6: _migrate_douyin_cleanup,
            7: _migrate_group_metadata,
            8: _migrate_message_times,
            9: _migrate_time_indexes,
            10: _migrate_message_media,
            11: _cleanup_dom_contact_duplicates,
            12: _cleanup_invalid_avatar_media,
            13: _migrate_reply_status_indexes,
            14: _migrate_message_clock_fields,
            15: _separate_legacy_clock_fields,
            16: _migrate_message_order_and_delivery,
            17: _migrate_douyin_video_cover_paths,
            18: _migrate_p0_workspace,
        })
        # account_deleted 独立于迁移版本补齐，保证旧库升级后删除账号可用
        _ensure_column(c, "dm_contacts", "account_deleted", "INTEGER DEFAULT 0")
        _backfill_contacts(c)


# ---- 落盘维护 ---------------------------------------------------------
def message_range() -> list[dict]:
    """各平台/账号的消息条数与时间跨度，用来确认历史窗口真的补进来了。"""
    with get_conn() as c:
        rows = c.execute("""
            SELECT platform, account, COUNT(*) AS messages,
                   MIN(COALESCE(sent_at,created_at)) AS oldest,
                   MAX(COALESCE(sent_at,created_at)) AS newest
            FROM messages GROUP BY platform, account
            ORDER BY messages DESC""").fetchall()
    return [dict(row) for row in rows]


def storage_health() -> dict:
    """库文件、WAL 体积、完整性、各表行数与最近备份，一眼看出是否落盘。"""
    data = db_stats(DB)
    data["integrity_ok"] = integrity_ok(DB)
    data["backup_dir"] = str(BACKUP_DIR)
    backups = []
    if BACKUP_DIR.exists():
        for path in sorted(BACKUP_DIR.glob("ops_center-*.db"))[-BACKUP_KEEP:]:
            try:
                stat = path.stat()
            except OSError:
                continue
            backups.append({
                "name": path.name,
                "size": stat.st_size,
                "mtime": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            })
    data["backups"] = backups
    try:
        data["message_range"] = message_range()
    except Exception:
        data["message_range"] = []
    return data


def checkpoint_storage(mode: str = "TRUNCATE") -> dict:
    """把 WAL 里已提交的聊天记录合并回主库文件。"""
    return db_checkpoint(DB, mode=mode)


def backup_storage(keep: int = BACKUP_KEEP) -> str:
    path = db_backup(DB, BACKUP_DIR, keep=keep, prefix="ops_center")
    return str(path) if path else ""


def maintain_storage(force_backup: bool = False, keep: int = BACKUP_KEEP) -> dict:
    """启动/退出时的落盘维护：先 checkpoint，再保证当天有一份可用备份。"""
    checkpoint_result = checkpoint_storage()
    day = datetime.now().strftime("%Y%m%d")
    daily = BACKUP_DIR / f"ops_center-{day}.db"
    created = ""
    if force_backup or not daily.exists():
        made = db_backup(DB, BACKUP_DIR, keep=keep, prefix="ops_center", stamp=day)
        created = str(made) if made else ""
    backup_path = created or (str(daily) if daily.exists() else "")
    return {"checkpoint": checkpoint_result, "backup": backup_path}


DEFAULT_RULES = []
DEFAULT_TEMPLATES = []


def _seed_defaults(c):
    if c.execute("SELECT COUNT(*) FROM dm_settings").fetchone()[0] == 0:
        cols = ",".join(DEFAULT_SETTINGS.keys())
        marks = ",".join("?" for _ in DEFAULT_SETTINGS)
        c.execute(f"INSERT INTO dm_settings (id,{cols}) VALUES (1,{marks})", list(DEFAULT_SETTINGS.values()))

    cleaned = c.execute("SELECT value FROM dm_meta WHERE key='generic_defaults_v1'").fetchone()
    if not cleaned:
        legacy_rules = [
            "银发 · 带爸妈咨询", "银发 · 报团避坑清单", "亲子 · 带娃咨询", "亲子 · 价格问询",
            "团建 · 方案与报价", "团建 · 行政避坑清单", "团建 · 案例与保障", "团建 · 首次咨询",
            "通用 · 价格与行程", "通用 · 领取资料", "通用 · 首次承接",
        ]
        legacy_templates = [
            "银发 · 首次承接", "银发 · 避坑清单", "亲子 · 首次承接", "亲子 · 价格问询",
            "团建 · 首次承接", "团建 · 方案报价", "团建 · 避坑清单", "团建 · 真实反馈",
            "团建 · 档期促销", "通用 · 问清三件事",
        ]
        c.executemany("DELETE FROM dm_rules WHERE name=?", [(name,) for name in legacy_rules])
        c.executemany("DELETE FROM message_templates WHERE name=?", [(name,) for name in legacy_templates])
        c.execute("UPDATE dm_contacts SET segment='unknown' WHERE segment IN ('silver','family','team')")
        c.execute("UPDATE dm_rules SET segment='' WHERE segment IN ('silver','family','team')")
        c.execute("INSERT OR REPLACE INTO dm_meta (key,value) VALUES ('generic_defaults_v1','1')")


def _backfill_contacts(c):
    rows = c.execute("SELECT * FROM messages WHERE contact_id IS NULL ORDER BY id").fetchall()
    for row in rows:
        item = dict(row)
        content = item.get("content") or ""
        intent = item.get("intent") or detect_intent(content)
        segment = detect_segment(content)
        sent_at = item.get("sent_at") or item.get("created_at")
        sort_at = item.get("sort_at") or sent_at
        sort_order = int(item.get("sort_order") or item["id"] or 0)
        ingested_at = item.get("ingested_at") or item.get("created_at") or _now()
        external = item.get("external_user_id") or item.get("author") or f"legacy-{item['id']}"
        contact_id = _upsert_contact(
            c,
            {
                "platform": item.get("platform", ""), "account": item.get("account", ""),
                "external_user_id": external, "author": item.get("author", ""),
            },
            content, intent, segment, sent_at, ingested_at,
            sort_at, sort_order,
            item.get("source_content", ""),
        )
        c.execute("UPDATE messages SET contact_id=?, external_user_id=? WHERE id=?",
                  (contact_id, external, item["id"]))


def prune_placeholder_messages(platform: str, any_direction: bool = False) -> int:
    """清掉伪造的未读占位；有真实内容时也移除“无法展示”提示。"""
    direction_clause = "" if any_direction else "AND x.direction='inbound'"
    with get_conn() as c:
        legacy = c.execute(
            """SELECT id, contact_id FROM messages
               WHERE platform=? AND (
                   content LIKE '您有 % 条未读消息%' OR
                   content LIKE '%收到一条新类型消息%')""",
            (platform,),
        ).fetchall()
        neutral = c.execute(
            """SELECT m.id, m.contact_id FROM messages m
               WHERE m.platform=? AND m.content='当前内容无法在平台上展示'
                 AND EXISTS (
                     SELECT 1 FROM messages x
                     WHERE x.contact_id=m.contact_id AND x.id<>m.id
                       """ + direction_clause + """
                       AND x.content<>'当前内容无法在平台上展示'
                       AND x.content NOT LIKE '您有 % 条未读消息%'
                 )""",
            (platform,),
        ).fetchall()
        rows = [*legacy, *neutral]
        removed_ids = [row["id"] for row in rows]
        if not removed_ids:
            return 0
        marks = ",".join("?" for _ in removed_ids)
        c.execute(f"DELETE FROM messages WHERE id IN ({marks})", removed_ids)
        c.execute(
            f"DELETE FROM dm_reply_logs WHERE inbound_message_id IN ({marks})",
            removed_ids,
        )
        contact_ids = {row["contact_id"] for row in rows if row["contact_id"]}
        for contact_id in contact_ids:
            c.execute("""UPDATE dm_contacts SET
                unread_count=(SELECT COUNT(*) FROM messages x
                    WHERE x.contact_id=dm_contacts.id AND x.direction='inbound' AND x.status='new'),
                message_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=dm_contacts.id),
                pending_delivery=(SELECT COUNT(*) FROM messages x
                    WHERE x.contact_id=dm_contacts.id AND x.direction='outbound'
                      AND x.delivery_status='ready')
                WHERE id=?""", (contact_id,))
    return len(removed_ids)


def _merge_douyin_contacts(c):
    """把历史联系人 external_user_id 归一成抖音用户 ID，合并同一人的多个会话。"""
    rows = c.execute(
        "SELECT id, external_user_id FROM dm_contacts WHERE platform='抖音'"
    ).fetchall()
    for row in rows:
        value = str(row["external_user_id"] or "")
        if not value.startswith("0:1:") or value.count(":") != 3:
            continue
        parts = value.split(":")
        stable = parts[2]
        keep = c.execute(
            "SELECT id FROM dm_contacts WHERE platform='抖音' AND external_user_id=?",
            (stable,),
        ).fetchone()
        if keep and keep["id"] != row["id"]:
            old_id, new_id = row["id"], keep["id"]
            c.execute(
                "UPDATE messages SET contact_id=?, external_user_id=? WHERE contact_id=?",
                (new_id, stable, old_id),
            )
            c.execute(
                "UPDATE dm_reply_logs SET contact_id=? WHERE contact_id=?",
                (new_id, old_id),
            )
            c.execute("DELETE FROM dm_contacts WHERE id=?", (old_id,))
        elif not keep:
            c.execute(
                "UPDATE dm_contacts SET external_user_id=? WHERE id=?",
                (stable, row["id"]),
            )


def _contacts_share_message(c, left_id: int, right_id: int) -> bool:
    """Require message-level evidence before merging same-name contacts."""
    row = c.execute("""
        SELECT 1
        FROM messages a JOIN messages b
          ON a.direction=b.direction
         AND COALESCE(a.content, '')=COALESCE(b.content, '')
         AND COALESCE(a.sent_at, a.created_at, '')
             =COALESCE(b.sent_at, b.created_at, '')
         AND COALESCE(a.media_url, '')=COALESCE(b.media_url, '')
        WHERE a.contact_id=? AND b.contact_id=?
        LIMIT 1""", (left_id, right_id)).fetchone()
    if row is not None:
        return True

    # 列表接口有时只给“当前内容无法在平台上展示”，而详情历史里没有
    # 这条占位消息，却保留了相同的最后来信时间。仅在一边确实只有一条
    # 占位消息时接受这种证据，避免把同名且都有正常消息的联系人合并。
    def is_placeholder_preview(contact_id: int) -> bool:
        counts = c.execute("""
            SELECT COUNT(*) total,
                   SUM(CASE WHEN content='当前内容无法在平台上展示'
                                 AND COALESCE(media_url, '')='' THEN 1 ELSE 0 END) placeholders
            FROM messages WHERE contact_id=?""", (contact_id,)).fetchone()
        return int(counts[0] or 0) == 1 and int(counts[1] or 0) == 1

    if not is_placeholder_preview(left_id) and not is_placeholder_preview(right_id):
        return False
    shared_time = c.execute("""
        SELECT 1 FROM dm_contacts a JOIN dm_contacts b
          ON COALESCE(a.last_inbound_at, '')=COALESCE(b.last_inbound_at, '')
        WHERE a.id=? AND b.id=? AND COALESCE(a.last_inbound_at, '')<>''
        LIMIT 1""", (left_id, right_id)).fetchone()
    return shared_time is not None


def merge_dom_contact_duplicates() -> int:
    with get_conn() as c:
        return _cleanup_dom_contact_duplicates(c)


def _cleanup_dom_contact_duplicates(c):
    """Merge duplicate creator-page contacts caused by rotating avatar signatures.

    Nicknames alone are never enough: every merge also needs an identical
    message direction, timestamp, content and media URL on both contacts.
    """
    rows = [dict(row) for row in c.execute("""
        SELECT id,nickname,account,is_group,segment,intent,stage,source_content,
               contact_info,traveler_count,origin,travel_date,notes,tags,
               auto_reply_enabled,first_seen_at,last_message_at,last_inbound_at,
               created_at,updated_at,company_name,budget,message_count,
               external_user_id,COALESCE(account_deleted,0) account_deleted
        FROM dm_contacts
        WHERE platform='抖音' AND nickname<>''
        ORDER BY account,nickname,message_count DESC,id""").fetchall()]
    grouped: dict[tuple[str, str, int, int], list[dict]] = {}
    for row in rows:
        key = (
            row["account"], row["nickname"], int(row["is_group"] or 0),
            int(row["account_deleted"] or 0),
        )
        grouped.setdefault(key, []).append(row)

    stage_rank = {
        "new": 0, "engaged": 1, "qualified": 2,
        "contacted": 3, "converted": 4, "lost": 5,
    }
    merged = 0
    for members in grouped.values():
        if len(members) < 2 or not any(
            str(row["external_user_id"] or "").startswith("dom-") for row in members
        ):
            continue
        keeper = max(
            members,
            key=lambda row: (
                int(row["message_count"] or 0),
                str(row["last_message_at"] or ""),
                int(row["id"]),
            ),
        )
        for other in members:
            if other["id"] == keeper["id"]:
                continue
            if not _contacts_share_message(c, keeper["id"], other["id"]):
                continue
            segment = keeper["segment"]
            if segment in (None, "", "unknown") and other["segment"] not in (None, "", "unknown"):
                segment = other["segment"]
            stage = keeper["stage"]
            if stage_rank.get(other["stage"], -1) > stage_rank.get(stage, -1):
                stage = other["stage"]
            first_seen = min(
                value for value in (
                    keeper["first_seen_at"], other["first_seen_at"], keeper["created_at"],
                ) if value
            )
            last_message = max(
                value for value in (
                    keeper["last_message_at"], other["last_message_at"], first_seen,
                ) if value
            )
            inbound_times = [
                value for value in (
                    keeper["last_inbound_at"], other["last_inbound_at"],
                ) if value
            ]
            c.execute("""UPDATE dm_contacts SET
                is_group=?,segment=?,intent=?,stage=?,source_content=?,contact_info=?,
                traveler_count=?,origin=?,travel_date=?,notes=?,tags=?,company_name=?,
                budget=?,auto_reply_enabled=?,first_seen_at=?,last_message_at=?,
                last_inbound_at=?,updated_at=? WHERE id=?""", (
                int(keeper["is_group"] or other["is_group"] or 0), segment,
                _priority_intent(keeper["intent"], other["intent"]), stage,
                keeper["source_content"] or other["source_content"],
                keeper["contact_info"] or other["contact_info"],
                keeper["traveler_count"] or other["traveler_count"],
                keeper["origin"] or other["origin"],
                keeper["travel_date"] or other["travel_date"],
                _merge_tags(keeper["notes"], other["notes"]),
                _merge_tags(keeper["tags"], other["tags"]),
                keeper["company_name"] or other["company_name"],
                keeper["budget"] or other["budget"],
                0 if not keeper["auto_reply_enabled"] or not other["auto_reply_enabled"] else 1,
                first_seen, last_message, max(inbound_times) if inbound_times else None,
                max(str(keeper["updated_at"] or ""), str(other["updated_at"] or "")),
                keeper["id"],
            ))
            c.execute(
                "UPDATE messages SET contact_id=?,external_user_id=? WHERE contact_id=?",
                (keeper["id"], keeper["external_user_id"], other["id"]),
            )
            c.execute(
                "UPDATE dm_reply_logs SET contact_id=? WHERE contact_id=?",
                (keeper["id"], other["id"]),
            )
            c.execute("DELETE FROM dm_contacts WHERE id=?", (other["id"],))
            _dedupe_contact_messages_in_conn(c, keeper["id"])
            c.execute("""UPDATE dm_contacts SET
                first_seen_at=COALESCE((SELECT MIN(COALESCE(x.sent_at,x.created_at)) FROM messages x
                    WHERE x.contact_id=dm_contacts.id), first_seen_at),
                last_message_at=COALESCE((SELECT MAX(COALESCE(x.sent_at,x.created_at)) FROM messages x
                    WHERE x.contact_id=dm_contacts.id), last_message_at),
                last_sort_at=COALESCE((SELECT MAX(COALESCE(x.sort_at,x.sent_at,x.created_at)) FROM messages x
                    WHERE x.contact_id=dm_contacts.id), last_sort_at),
                last_inbound_at=COALESCE((SELECT MAX(COALESCE(x.sent_at,x.created_at)) FROM messages x
                    WHERE x.contact_id=dm_contacts.id AND x.direction='inbound'), last_inbound_at)
                WHERE id=?""", (keeper["id"],))
            merged += 1
    return merged


def _cleanup_invalid_avatar_media(c):
    """Remove avatar thumbnails that older DOM scanners stored as messages."""
    rows = c.execute("""
        SELECT id,contact_id FROM messages
        WHERE platform='抖音' AND (
            lower(COALESCE(media_url, '')) LIKE '%/aweme-avatar/%' OR
            lower(COALESCE(media_thumb_url, '')) LIKE '%/aweme-avatar/%'
        )""").fetchall()
    if not rows:
        return 0
    message_ids = [row["id"] for row in rows]
    marks = ",".join("?" for _ in message_ids)
    c.execute(
        f"DELETE FROM dm_reply_logs WHERE inbound_message_id IN ({marks}) "
        f"OR outbound_message_id IN ({marks})",
        message_ids + message_ids,
    )
    c.execute(f"DELETE FROM messages WHERE id IN ({marks})", message_ids)
    for contact_id in {row["contact_id"] for row in rows if row["contact_id"]}:
        _dedupe_contact_messages_in_conn(c, contact_id)
    return len(message_ids)


def _migrate_douyin_cleanup(c):
    """删除历史伪造的未读占位，并修正把消息预览拼进昵称的联系人。"""
    rows = c.execute(
        """SELECT id, contact_id FROM messages
           WHERE platform='抖音' AND (
               content LIKE '您有 % 条未读消息%' OR
               content LIKE '%收到一条新类型消息%')"""
    ).fetchall()
    if rows:
        ids = [row["id"] for row in rows]
        marks = ",".join("?" for _ in ids)
        c.execute(f"DELETE FROM messages WHERE id IN ({marks})", ids)
        c.execute(
            f"DELETE FROM dm_reply_logs WHERE inbound_message_id IN ({marks})",
            ids,
        )
        contact_ids = {row["contact_id"] for row in rows if row["contact_id"]}
        for contact_id in contact_ids:
            c.execute("""UPDATE dm_contacts SET
                unread_count=(SELECT COUNT(*) FROM messages x
                    WHERE x.contact_id=dm_contacts.id AND x.direction='inbound' AND x.status='new'),
                message_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=dm_contacts.id),
                pending_delivery=(SELECT COUNT(*) FROM messages x
                    WHERE x.contact_id=dm_contacts.id AND x.direction='outbound'
                      AND x.delivery_status='ready')
                WHERE id=?""", (contact_id,))
    markers = ("收到一条新类型消息", "您有", "请打开抖音", "未读消息", "当前内容无法在平台上展示")
    for row in c.execute(
        "SELECT id, nickname, external_user_id FROM dm_contacts WHERE platform='抖音'"
    ).fetchall():
        name = str(row["nickname"] or "")
        if not any(marker in name for marker in markers):
            continue
        cut = re.split(r"\d{1,2}:\d{2}", name)[0].strip()
        new_name = (
            cut if cut and not any(marker in cut for marker in markers)
            else str(row["external_user_id"] or "抖音用户")
        )
        c.execute(
            "UPDATE dm_contacts SET nickname=? WHERE id=?", (new_name, row["id"])
        )


def detect_segment(text: str, explicit: str = "") -> str:
    if explicit in SEGMENTS:
        return explicit
    return "unknown"


def detect_intent(text: str) -> str:
    text = (text or "").lower()
    if any(word in text for word in HIGH_INTENT_WORDS):
        return "high"
    if any(word in text for word in MEDIUM_INTENT_WORDS):
        return "medium"
    return "low"


def _priority_intent(*values) -> str:
    rank = {"low": 0, "medium": 1, "high": 2}
    return max((v or "low" for v in values), key=lambda x: rank.get(x, 0))


def _clean(value, limit=2000) -> str:
    return str(value or "").strip()[:limit]


def _as_bool(value, default=True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("", "0", "false", "no", "off")


def _split_keywords(value: str) -> list[str]:
    return [x.strip().lower() for x in re.split(r"[,，、;；\n|]+", value or "") if x.strip()]


AI_SAFE_PATTERNS = (
    (re.compile(r"1[3-9]\d{9}"), "手机号"),
    (re.compile(r"(?:微信|v信|vx|薇信|wx)\s*[:：]?\s*[a-zA-Z][a-zA-Z0-9_-]{4,}"), "微信号"),
    (re.compile(r"(?:微信|v信|vx|薇信|wx)\s*[:：]?\s*\d{5,}"), "微信号"),
    (re.compile(r"(?:加微|微我|私我|加v)\b"), "引导加联系方式"),
    (re.compile(r"(?:保证|承诺|包治|根治|绝对|100%|全网最低|最低价|仅此一天|限时抢购|名额有限|先到先得)"), "绝对化承诺"),
)


def _ai_text_issues(text: str) -> list[str]:
    """检查 AI 生成的回复是否疑似编造联系方式或做出绝对化承诺。"""
    issues = []
    for pattern, label in AI_SAFE_PATTERNS:
        if pattern.search(text or ""):
            issues.append(label)
    return issues


_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_to_int(value: str) -> int:
    if not value:
        return 0
    if value.isdigit():
        return int(value)
    if value == "十":
        return 10
    if "十" in value:
        left, _, right = value.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    return _CN_DIGITS.get(value[0], 0)


_BUDGET_AMOUNT = r"(?:\d+(?:\.\d+)?|[一二两三四五六七八九十百千万]+)\s*(?:万|千|[kK]|元|块)?"
_BUDGET_RANGE = _BUDGET_AMOUNT + r"(?:\s*[-~～—至到]\s*" + _BUDGET_AMOUNT + r")?"


def _extract_budget(text: str) -> str:
    per_person = re.search(
        r"(?:(?:人均|每人|每位|单人|一位)\s*(?:预算|费用|大概|大约|在|是)?"
        r"|(?:总)?预算\s*(?:人均|每人|每位|单人|一人))\s*[：:]?\s*"
        r"(" + _BUDGET_RANGE + r"(?:\s*(?:左右|以内|以下|以上))?)", text, re.I)
    if per_person:
        return ("人均 " + per_person.group(1))[:80]
    per_suffix = re.search(
        r"(" + _BUDGET_RANGE + r")\s*(?:(?:/|每)\s*(?:人|位)|一人)", text, re.I)
    if per_suffix:
        return ("人均 " + per_suffix.group(1))[:80]
    total = re.search(
        r"(?:总预算|预算(?:大概|大约|在|是|为|范围)?|费用(?:大概|大约)?)\s*[：:]?\s*"
        r"(" + _BUDGET_RANGE + r"(?:\s*(?:左右|以内|以下|以上))?)", text, re.I)
    if total:
        return re.sub(r"\s+", "", total.group(1))[:80]
    return ""


def _extract_company(text: str) -> str:
    match = re.search(
        r"([\u4e00-\u9fa5A-Za-z0-9（）()·&]{2,24}"
        r"(?:股份有限公司|有限公司|集团|公司|工厂|厂|银行|学校|医院|事务所|工作室))", text)
    if not match:
        return ""
    value = re.sub(
        r"^(?:我们公司(?:是|叫)?|我们(?:是|来自)?|我司(?:是)?|公司(?:是|叫)?|来自|就职于)\s*",
        "", match.group(1))
    if value in ("公司", "企业", "工厂", "工作室", "我们公司", "你们公司", "本公司", "贵公司"):
        return ""
    if re.search(r"(?:\d|[一二两三四五六七八九十])\s*(?:个|号)?\s*(?:多|余)?\s*人"
                 r"(?:公司|企业|工厂)$", value):
        return ""
    return value[:80]


def extract_lead_fields(text: str) -> dict:
    text = text or ""
    travelers = 0
    mixed = re.search(r"([0-9一二两三四五六七八九十]+)\s*大\s*([0-9一二两三四五六七八九十]+)\s*小", text)
    if mixed:
        travelers = _cn_to_int(mixed.group(1)) + _cn_to_int(mixed.group(2))
    if not travelers:
        match = re.search(
            r"([0-9一二两三四五六七八九十]{1,3})\s*(?:多|余)?\s*(?:个|号)?\s*"
            r"(?:位|人|口)(?:出行|一起|左右)?", text)
        if match:
            travelers = _cn_to_int(match.group(1))

    origin = ""
    match = re.search(r"(?:从|在)\s*([\u4e00-\u9fa5]{2,8}?)\s*(?:出发|走|过去|过来)", text)
    if match:
        origin = match.group(1)
    if not origin:
        match = re.search(r"(?:出发地|出发城市)[：:\s]*([\u4e00-\u9fa5]{2,8})", text)
        if match:
            origin = match.group(1)

    travel_date = ""
    date_pattern = (
        r"(?:\d{1,2}月(?:上|中|下)旬|\d{1,2}月\d{1,2}[日号]?|\d{1,2}月份?|"
        r"明年(?:上|中|下)?半年|明年[一二三四五六七八九十]{1,2}月|\d{4}年\d{1,2}月|"
        r"[Qq][1-4]|年底|年内|年前|开年|本月|下月|这个月|下个月|"
        r"下周[一二三四五六日天]|这周[一二三四五六日天]|周末|国庆|重阳|元旦|春节|"
        r"暑假|寒假|十一|五一|中秋|端午|清明|月底|月初|\d{1,2}[./-]\d{1,2})"
    )
    for match in re.finditer(date_pattern, text):
        value = match.group(0)
        if re.fullmatch(r"\d{1,2}[./-]\d{1,2}", value):
            before = text[max(0, match.start() - 10):match.start()]
            after = text[match.end():match.end() + 3]
            if re.search(r"预算|费用|报价|人均", before) or re.match(r"\s*(?:万|千|[kK]|元|块)", after):
                continue
        travel_date = value
        break

    contact_info = ""
    match = re.search(r"1[3-9]\d{9}", text)
    if match:
        contact_info = match.group(0)
    else:
        match = re.search(r"(?:微信|vx|v信|加v|加微)[:：\s]*([A-Za-z0-9_-]{5,30})", text, re.I)
        if match:
            contact_info = match.group(1)
    return {
        "traveler_count": travelers, "origin": origin,
        "travel_date": travel_date, "contact_info": contact_info,
        "company_name": _extract_company(text), "budget": _extract_budget(text),
    }


def _merge_tags(*values) -> str:
    tags = []
    for value in values:
        for item in re.split(r"[,，、;；\n]+", value or ""):
            item = item.strip()
            if item and item not in tags:
                tags.append(item)
    return ",".join(tags)


def _external_id(item: dict, content: str) -> str:
    value = _clean(item.get("external_user_id") or item.get("user_id") or item.get("author"), 120)
    if value:
        return value
    raw = f"{item.get('platform','')}|{item.get('account','')}|{content}".encode("utf-8")
    return "anon-" + hashlib.sha1(raw).hexdigest()[:16]


def _upsert_contact(
    c, item: dict, content: str, intent: str, segment: str,
    sent_at: str | None, ingested_at: str,
    sort_at: str | None = None, sort_order: int = 0,
    source_content: str = "", direction: str = "inbound",
):
    platform = _clean(item.get("platform") or "抖音", 40)
    account = _clean(item.get("account"), 120)
    external = _external_id(item, content)
    nickname = _clean(item.get("nickname") or item.get("author"), 80)
    # 我方发出的消息 author 是“我”，不能拿去覆盖联系人昵称。
    if direction != "inbound" and not item.get("nickname"):
        nickname = ""
    is_group = 1 if item.get("is_group") else 0
    fields = extract_lead_fields(content)
    raw_conversation_id = _clean(item.get("raw_conversation_id"), 200)
    conversation_type = int(item.get("conversation_type") or 0)
    conversation_short_id = _clean(item.get("conversation_short_id"), 80)
    peer_user_id = _clean(item.get("peer_user_id"), 160)
    contact_sort_at = sort_at or sent_at or ingested_at
    row = c.execute(
        "SELECT * FROM dm_contacts WHERE platform=? AND account=? AND external_user_id=?",
        (platform, account, external),
    ).fetchone()
    if not row:
        stage = "qualified" if fields["contact_info"] and intent == "high" else ("engaged" if intent == "high" else "new")
        cur = c.execute("""INSERT INTO dm_contacts
            (platform,account,external_user_id,nickname,is_group,segment,intent,stage,source_content,
             contact_info,traveler_count,origin,travel_date,company_name,budget,
             first_seen_at,last_message_at,last_inbound_at,created_at,updated_at,
             external_conversation_id,conversation_type,conversation_short_id,peer_user_id,
             last_sort_at,last_sort_order)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (platform, account, external, nickname or "匿名用户", is_group, segment, intent, stage,
             _clean(source_content, 500), fields["contact_info"], fields["traveler_count"],
             fields["origin"], fields["travel_date"], fields["company_name"], fields["budget"],
             ingested_at, sent_at, sent_at if direction == "inbound" else None,
             ingested_at, ingested_at, raw_conversation_id, conversation_type,
             conversation_short_id, peer_user_id, contact_sort_at, int(sort_order or 0)))
        _new_id = int(cur.lastrowid)
        _record_stage_change(c, _new_id, "", stage, "消息自动识别创建线索", "system")
        # P1-5 事件：新线索落库即推 lead.created（签名推送，订阅者无则空转）
        try:
            import event_bus
            event_bus.emit("lead.created", {"contactId": _new_id, "platform": platform,
                                            "account": account, "intent": intent, "stage": stage})
        except Exception:
            pass
        return _new_id

    new_segment = segment if segment != "unknown" else row["segment"]
    if item.get("segment") in SEGMENTS and item.get("segment") != "unknown":
        new_segment = item["segment"]
    new_intent = _priority_intent(row["intent"], intent)
    new_stage = row["stage"]
    if new_stage in ("new", "engaged") and new_intent == "high":
        new_stage = "qualified" if (fields["contact_info"] or row["contact_info"]) else "engaged"
    next_sort_at = str(row["last_sort_at"] or "")
    next_sort_order = int(row["last_sort_order"] or 0)
    if str(contact_sort_at or "") >= next_sort_at:
        next_sort_at = str(contact_sort_at or next_sort_at)
        if int(sort_order or 0) >= next_sort_order:
            next_sort_order = int(sort_order or next_sort_order)
    c.execute("""UPDATE dm_contacts SET nickname=?,is_group=?,segment=?,intent=?,stage=?,source_content=?,
        contact_info=?,traveler_count=?,origin=?,travel_date=?,company_name=?,budget=?,account_deleted=0,last_message_at=?,
        last_inbound_at=?,updated_at=?,external_conversation_id=?,conversation_type=?,
        conversation_short_id=?,peer_user_id=?,last_sort_at=?,last_sort_order=? WHERE id=?""",
        (nickname or row["nickname"], 1 if item.get("is_group") else row["is_group"],
         new_segment, new_intent, new_stage,
         _clean(source_content, 500) or row["source_content"],
         fields["contact_info"] or row["contact_info"],
         fields["traveler_count"] or row["traveler_count"],
         fields["origin"] or row["origin"], fields["travel_date"] or row["travel_date"],
         fields["company_name"] or row["company_name"], fields["budget"] or row["budget"],
         max(row["last_message_at"] or sent_at, sent_at) if sent_at else row["last_message_at"],
         (max(row["last_inbound_at"] or sent_at, sent_at)
          if direction == "inbound" and sent_at else row["last_inbound_at"]),
         ingested_at,
         raw_conversation_id or row["external_conversation_id"],
         conversation_type or int(row["conversation_type"] or 0),
         conversation_short_id or row["conversation_short_id"],
         peer_user_id or row["peer_user_id"],
         next_sort_at, next_sort_order, row["id"]))
    _record_stage_change(
        c, int(row["id"]), str(row["stage"] or ""), str(new_stage or ""),
        "消息自动识别更新阶段", "system",
    )
    return row["id"]


def _get_settings(c) -> dict:
    row = c.execute("SELECT * FROM dm_settings WHERE id=1").fetchone()
    if not row:
        return dict(DEFAULT_SETTINGS)
    data = dict(row)
    for key in ("enabled", "reply_comments", "ai_fallback"):
        data[key] = int(data.get(key) or 0)
    data["ai_max_per_day"] = int(data.get("ai_max_per_day") or 0)
    return data


def _public_settings(settings: dict) -> dict:
    data = dict(settings)
    data.pop("id", None)
    data.pop("created_at", None)
    return data


def _within_working_hours(settings: dict, now: datetime | None = None) -> bool:
    now = now or datetime.now()
    weekdays = {x.strip() for x in str(settings.get("weekdays") or "1,2,3,4,5,6,7").split(",")}
    if str(now.isoweekday()) not in weekdays:
        return False
    try:
        start = datetime.strptime(str(settings.get("working_start") or "00:00"), "%H:%M").time()
        end = datetime.strptime(str(settings.get("working_end") or "23:59"), "%H:%M").time()
    except ValueError:
        return True
    current = now.time()
    if start <= end:
        return start <= current <= end
    return current >= start or current <= end


def _match_rule(c, segment: str, content: str, platform: str) -> dict | None:
    rows = c.execute("""SELECT * FROM dm_rules WHERE enabled=1
        AND (platform='' OR platform=?) AND (segment='' OR segment IN (?,?))
        ORDER BY priority DESC, id ASC""", (platform, segment, "")).fetchall()
    text = (content or "").lower()
    for row in rows:
        rule = dict(row)
        if rule["segment"] and rule["segment"] != segment:
            continue
        keywords = _split_keywords(rule["keywords"])
        if not keywords:
            return rule
        hits = [word for word in keywords if word in text]
        if rule["match_type"] == "all" and len(hits) == len(keywords):
            return rule
        if rule["match_type"] != "all" and hits:
            return rule
    return None


def _reply_style(platform: str) -> str:
    return PLATFORM_STYLES.get(platform, "自然、真诚、先回答问题，再问清人数、出发城市和日期")


def _render_reply(template: str, contact: dict, platform: str) -> str:
    travelers = contact.get("traveler_count") or 0
    values = {
        "greeting": PLATFORM_GREETINGS.get(platform, "你好，"),
        "nickname": contact.get("nickname") or "朋友",
        "platform": platform,
        "segment": SEGMENTS.get(contact.get("segment"), "未分类"),
        "origin": contact.get("origin") or "你所在的城市",
        "travelers": f"{travelers}位" if travelers else "出行人数",
        "travel_date": contact.get("travel_date") or "大概日期",
        "company": contact.get("company_name") or "公司/单位",
        "budget": contact.get("budget") or "预算范围",
    }
    text = template or ""
    for key, value in values.items():
        text = text.replace("{" + key + "}", str(value))
    text = re.sub(r"[ \t]+", " ", text).strip()
    return text[:600]


def _auto_state(c, contact: dict, settings: dict, content: str, msg_type: str,
                rule: dict | None = None) -> tuple[str, str]:
    if not settings.get("enabled"):
        return "skip", "自动回复总开关已关闭"
    if not contact.get("auto_reply_enabled", 1):
        return "skip", "该客户已关闭自动回复"
    if msg_type == "comment" and not settings.get("reply_comments"):
        return "skip", "评论自动回复未开启"
    stop_words = _split_keywords(settings.get("stop_keywords"))
    hit_stop = [word for word in stop_words if word in (content or "").lower()]
    if hit_stop:
        row = c.execute("SELECT tags FROM dm_contacts WHERE id=?", (contact["id"],)).fetchone()
        tags = _merge_tags(row["tags"] if row else "", "需人工")
        c.execute("UPDATE dm_contacts SET tags=?,updated_at=? WHERE id=?",
                  (tags, _now(), contact["id"]))
        return "skip", "命中转人工关键词：" + "、".join(hit_stop[:3])

    cooldown = int(settings.get("cooldown_minutes") or 0)
    if rule and int(rule.get("cooldown_minutes") or 0):
        cooldown = int(rule["cooldown_minutes"])
    if cooldown:
        since = (datetime.now() - timedelta(minutes=cooldown)).strftime("%Y-%m-%d %H:%M:%S")
        count = c.execute("""SELECT COUNT(*) FROM dm_reply_logs
            WHERE contact_id=? AND created_at>=? AND status IN ('sent','ready')""",
            (contact["id"], since)).fetchone()[0]
        if count:
            return "skip", f"{cooldown} 分钟内已自动回复过，避免连发"

    max_per_day = int(settings.get("max_per_day") or 0)
    if max_per_day:
        today = datetime.now().strftime("%Y-%m-%d")
        # 用范围比较而不是 substr(created_at,1,10)=?：
        # created_at 统一是 'YYYY-MM-DD HH:MM:SS' 格式，字典序即时间序，
        # 范围条件可以直接走索引；substr() 会让 SQLite 全表扫描。
        day_start = f"{today} 00:00:00"
        day_end = f"{today} 23:59:59"
        count = c.execute("""SELECT COUNT(*) FROM dm_reply_logs
            WHERE contact_id=? AND created_at>=? AND created_at<=?
            AND status IN ('sent','ready')""",
            (contact["id"], day_start, day_end)).fetchone()[0]
        if count >= max_per_day:
            return "skip", f"今日自动回复已达 {max_per_day} 条上限"

    if rule and rule.get("once_per_contact"):
        count = c.execute("""SELECT COUNT(*) FROM dm_reply_logs
            WHERE contact_id=? AND rule_id=? AND status IN ('sent','ready')""",
            (contact["id"], rule["id"])).fetchone()[0]
        if count:
            return "skip", "该规则对同一客户只回复一次"

    if not _within_working_hours(settings):
        return "draft", "当前不在自动发送时段，已生成待人工发送"
    return "send", ""


def _log_reply(c, contact_id: int, inbound_id: int, outbound_id: int | None,
               rule_id: int | None, status: str, reason: str, text: str,
               ai_used: int = 0):
    c.execute("""INSERT INTO dm_reply_logs
        (contact_id,inbound_message_id,outbound_message_id,rule_id,status,reason,reply_text,ai_used,created_at)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (contact_id, inbound_id, outbound_id, rule_id, status, reason, text, ai_used, _now()))


def _mark_outbound_sent(
    c, out_id: int, *, sent_at: str | None = None,
    platform_message_id: str = "", client_message_id: str = "",
    acknowledgement: dict | None = None,
) -> str:
    """Record the actual successful send clock separately from generation time."""
    sent_at = _clean(sent_at, 40) or _now()
    row = c.execute(
        "SELECT contact_id FROM messages WHERE id=?", (out_id,),
    ).fetchone()
    platform_message_id = _clean(platform_message_id, 160)
    client_message_id = _clean(client_message_id, 160)
    ack_json = json.dumps(acknowledgement or {}, ensure_ascii=False)[:4000]
    c.execute("""UPDATE messages SET sent_at=?,sort_at=?,time_source='platform_ack',
        external_message_id=CASE WHEN ?<>'' THEN ? ELSE external_message_id END,
        platform_sequence=CASE WHEN ?<>'' THEN ? ELSE platform_sequence END,
        client_message_id=CASE WHEN ?<>'' THEN ? ELSE client_message_id END,
        provider_data=? WHERE id=?""", (
        sent_at, sent_at, platform_message_id, platform_message_id,
        platform_message_id, platform_message_id,
        client_message_id, client_message_id, ack_json, out_id,
    ))
    if row and row["contact_id"]:
        c.execute("""UPDATE dm_contacts SET last_message_at=?,last_sort_at=?,updated_at=?
            WHERE id=?""", (sent_at, sent_at, sent_at, row["contact_id"]))
    return sent_at


def _insert_outbound(c, contact: dict, text: str, status: str, rule_id: int | None,
                     auto: bool = True, client_message_id: str = "") -> int:
    now = _now()
    client_message_id = _clean(client_message_id, 160) or uuid.uuid4().hex
    sort_order = int(c.execute(
        "SELECT COALESCE(MAX(sort_order),0)+1 FROM messages WHERE contact_id=?",
        (contact["id"],),
    ).fetchone()[0] or 1)
    cur = c.execute("""INSERT INTO messages
        (platform,account,msg_type,author,content,source_content,intent,status,
         created_at,sent_at,ingested_at,time_source,sort_at,sort_order,order_source,
         raw_conversation_id,conversation_type,conversation_short_id,
         client_message_id,
         contact_id,external_user_id,direction,delivery_status,auto_reply_status,matched_rule_id)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (contact["platform"], contact["account"], "dm", "我", text, "", contact["intent"],
         "auto", now, None, now, "local_reply_pending",
         now, sort_order, "local_outbox",
         _clean(contact.get("external_conversation_id"), 200),
         int(contact.get("conversation_type") or 0),
         _clean(contact.get("conversation_short_id"), 80),
         client_message_id,
         contact["id"], contact["external_user_id"], "outbound",
         "pending", "auto" if auto else "manual", rule_id))
    out_id = cur.lastrowid
    c.execute("UPDATE dm_contacts SET updated_at=? WHERE id=?", (now, contact["id"]))
    return out_id


def _insert_outbound_media(c, contact: dict, media_type: str, media_path: str,
                           content: str, client_message_id: str = "") -> int:
    now = _now()
    client_message_id = _clean(client_message_id, 160) or uuid.uuid4().hex
    sort_order = int(c.execute(
        "SELECT COALESCE(MAX(sort_order),0)+1 FROM messages WHERE contact_id=?",
        (contact["id"],),
    ).fetchone()[0] or 1)
    cur = c.execute("""INSERT INTO messages
        (platform,account,msg_type,author,content,source_content,media_type,media_path,
         intent,status,created_at,sent_at,ingested_at,time_source,sort_at,sort_order,
         order_source,raw_conversation_id,conversation_type,conversation_short_id,
         client_message_id,
         contact_id,external_user_id,direction,
         delivery_status,auto_reply_status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (contact["platform"], contact["account"], "dm", "我", content, "",
         media_type, media_path, contact["intent"], "replied",
         now, None, now, "local_reply_pending", now, sort_order,
         "local_outbox", _clean(contact.get("external_conversation_id"), 200),
         int(contact.get("conversation_type") or 0),
         _clean(contact.get("conversation_short_id"), 80),
         client_message_id, contact["id"],
         contact["external_user_id"], "outbound", "pending", "manual"))
    out_id = cur.lastrowid
    c.execute("UPDATE dm_contacts SET updated_at=? WHERE id=?", (now, contact["id"]))
    return out_id


def _build_ai_reply(c, contact: dict, content: str, platform: str,
                    instructions: str = "") -> str:
    history = c.execute("""SELECT direction,content FROM messages WHERE contact_id=?
        ORDER BY id DESC LIMIT 4""", (contact["id"],)).fetchall()
    history_text = "\n".join(
        ("客户：" if row["direction"] == "inbound" else "客服：") + str(row["content"])
        for row in reversed(history)
    )
    known = []
    for label, value in (
        ("客户称呼", contact.get("nickname")),
        ("出行人数", contact.get("traveler_count")),
        ("出发地", contact.get("origin")),
        ("意向日期", contact.get("travel_date")),
        ("预算", contact.get("budget")),
        ("公司/单位", contact.get("company_name")),
        ("联系方式", contact.get("contact_info")),
    ):
        if value:
            known.append(f"{label}：{value}")
    if contact.get("source_content"):
        known.append(f"客户关注内容：{contact['source_content']}")
    known_text = "\n".join(known) or "暂未掌握其他线索信息"
    extra = ""
    if instructions and instructions.strip():
        extra = "\n回复口径/额外要求：" + instructions.strip()
    prompt = (
        "你是品牌私信客服。请用中文回复最后一条客户私信，60-100字。" + "\n"
        f"平台：{platform}；平台语气：{_reply_style(platform)}。\n"
        "已知客户线索：\n" + known_text + "\n"
        + (ai_content._knowledge_context() + "\n" if ai_content._knowledge_context() else "")
        + "要求：先回应客户关注点；已知信息不要重复提问；只追问1-2个仍缺少的关键信息"
        "（例如人数、出发地、日期、预算或联系方式）；不要编造价格、库存、优惠、效果、"
        "资质或服务承诺；不要硬推。只输出回复正文。" + extra + "\n"
        f"对话记录：\n{history_text}\n"
    )
    with ai_content.ai_call_context("dm_reply", "system"):
        text = ai_content._call_with_retry(prompt, max_tokens=500, timeout=30)
    return _clean(text, 260)


def _ai_quota_ok(c, settings: dict) -> tuple[bool, str]:
    cap = int(settings.get("ai_max_per_day") or 0)
    if not cap:
        return True, ""
    today_start = datetime.now().strftime("%Y-%m-%d 00:00:00")
    tomorrow_start = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d 00:00:00")
    used = c.execute("""SELECT COUNT(*) FROM dm_reply_logs
        WHERE ai_used=1 AND created_at>=? AND created_at<?""",
        (today_start, tomorrow_start)).fetchone()[0]
    if used >= cap:
        return False, f"今日 AI 自动回复已达 {cap} 条上限"
    return True, ""


def _prepare_auto_reply(c, contact: dict, inbound: dict, settings: dict,
                        force_draft: bool = False) -> dict:
    content = inbound.get("content") or ""
    platform = contact.get("platform") or ""
    msg_type = inbound.get("msg_type") or "dm"
    rule = _match_rule(c, contact.get("segment") or "unknown", content, platform)
    state, reason = _auto_state(c, contact, settings, content, msg_type, rule)
    if state == "send" and force_draft:
        state = "draft"
        reason = "本地同步只读模式，回复已生成待人工发送"
    if state == "skip":
        _log_reply(c, contact["id"], inbound["id"], None, rule["id"] if rule else None,
                   "skipped", reason, "")
        return {"status": "skipped", "reason": reason, "reply": "",
                "rule_id": rule["id"] if rule else None,
                "rule_name": rule["name"] if rule else "",
                "outbound_message_id": None, "send": False}

    use_ai = bool(rule and rule.get("reply_mode") == "ai") or (
        not rule and bool(settings.get("ai_fallback")))
    if use_ai:
        allowed, quota_reason = _ai_quota_ok(c, settings)
        if not allowed:
            _log_reply(c, contact["id"], inbound["id"], None,
                       rule["id"] if rule else None, "skipped", quota_reason, "")
            return {"status": "skipped", "reason": quota_reason, "reply": "",
                    "rule_id": rule["id"] if rule else None,
                    "rule_name": rule["name"] if rule else "",
                    "outbound_message_id": None, "send": False}

    text = ""
    ai_used = 0
    if rule and rule.get("reply_mode") == "ai":
        try:
            text = _build_ai_reply(c, contact, content, platform,
                                   instructions=rule.get("ai_prompt") or "")
            ai_used = 1
        except Exception as exc:
            fallback_template = (rule.get("reply_template") or "").strip()
            if fallback_template:
                text = _render_reply(fallback_template, contact, platform)
                reason = "AI 生成失败，已回退固定模板"
            else:
                reason = "AI 生成失败：" + str(exc)[:120]
                _log_reply(c, contact["id"], inbound["id"], None, rule["id"],
                           "skipped", reason, "")
                return {"status": "skipped", "reason": reason, "reply": "",
                        "rule_id": rule["id"], "rule_name": rule["name"],
                        "outbound_message_id": None, "send": False}
    elif rule:
        text = _render_reply(rule["reply_template"], contact, platform)
    elif settings.get("ai_fallback"):
        try:
            text = _build_ai_reply(c, contact, content, platform)
            ai_used = 1
        except Exception as exc:
            reason = "AI 兜底生成失败：" + str(exc)[:120]
            _log_reply(c, contact["id"], inbound["id"], None, None, "skipped", reason, "")
            return {"status": "skipped", "reason": reason, "reply": "", "rule_id": None,
                    "rule_name": "", "outbound_message_id": None, "send": False}
    else:
        reason = "没有命中回复规则，且未开启 AI 兜底"
        _log_reply(c, contact["id"], inbound["id"], None, None, "skipped", reason, "")
        return {"status": "skipped", "reason": reason, "reply": "", "rule_id": None,
                "rule_name": "", "outbound_message_id": None, "send": False}

    if not text:
        reason = "规则内容为空"
        _log_reply(c, contact["id"], inbound["id"], None, rule["id"] if rule else None,
                   "skipped", reason, "")
        return {"status": "skipped", "reason": reason, "reply": "",
                "rule_id": rule["id"] if rule else None,
                "rule_name": rule["name"] if rule else "",
                "outbound_message_id": None, "send": False}

    if ai_used:
        issues = _ai_text_issues(text)
        if issues:
            reason = "AI 回复疑似含敏感内容（" + "、".join(issues) + "），已转人工"
            out_id = _insert_outbound(c, contact, text, "auto",
                                      rule["id"] if rule else None, auto=True)
            c.execute("UPDATE messages SET delivery_status='ready', auto_reply_status='ready' WHERE id=?", (out_id,))
            c.execute("UPDATE messages SET auto_reply_status=? WHERE id=?",
                      ("ready", inbound["id"]))
            row = c.execute("SELECT tags FROM dm_contacts WHERE id=?", (contact["id"],)).fetchone()
            c.execute("UPDATE dm_contacts SET tags=?,updated_at=? WHERE id=?",
                      (_merge_tags(row["tags"] if row else "", "需人工"), _now(), contact["id"]))
            _log_reply(c, contact["id"], inbound["id"], out_id,
                       rule["id"] if rule else None, "ready", reason, text, ai_used=1)
            return {"status": "ready", "reason": reason, "reply": text,
                    "rule_id": rule["id"] if rule else None,
                    "rule_name": rule["name"] if rule else "AI 兜底",
                    "outbound_message_id": out_id, "send": False}

    out_id = _insert_outbound(c, contact, text, "auto", rule["id"] if rule else None, auto=True)
    if state == "draft":
        c.execute("UPDATE messages SET delivery_status='ready', auto_reply_status='ready' WHERE id=?", (out_id,))
    c.execute("UPDATE messages SET auto_reply_status=? WHERE id=?",
              ("ready" if state == "draft" else "pending", inbound["id"]))
    _log_reply(c, contact["id"], inbound["id"], out_id, rule["id"] if rule else None,
               "ready" if state == "draft" else "pending", reason, text, ai_used=ai_used)
    return {"status": "ready" if state == "draft" else "pending", "reason": reason,
            "reply": text, "rule_id": rule["id"] if rule else None,
            "rule_name": rule["name"] if rule else "AI 兜底",
            "outbound_message_id": out_id, "send": state == "send"}


def _deliver_lease_timeout() -> float:
    """私信发送等待账号租约的上限（秒）。

    以前写死 600s：一旦别的任务（同步/保活/发布）占着同一账号，用户点发送后
    要干等 10 分钟才收到「正被其他任务占用」——这是「发一条消息很久」的主因。
    私信本身是秒级动作，拿不到锁就该快速失败，让用户立刻看到「稍后重试」。
    """
    import os

    try:
        return max(5.0, float(os.environ.get("FLOWOPS_DM_LEASE_TIMEOUT", "45") or 45))
    except ValueError:
        return 45.0


def _deliver_outbound(out_id: int, payload: dict, settings: dict) -> dict:
    from utils.account_serial import account_lease, account_lock_key
    _acct_key = account_lock_key(
        payload.get('platform'),
        account_id=payload.get('account_id'),
        account_name=str(payload.get('account') or ''),
        cookie=str(payload.get('cookie') or ''),
    )
    with account_lease(_acct_key, timeout=_deliver_lease_timeout()):
        return _deliver_outbound_inner(out_id, payload, settings)


def _delivery_block_error(platform: str, account, external_user_id: str) -> str:
    """8610 记账：返回给操作员看的文案（不是 8610 就返回空串）。"""
    try:
        import dm_delivery_guard

        state = dm_delivery_guard.record_failure(
            platform, str(account or ""), external_user_id, "平台限制（8610）",
        )
    except Exception:
        return ""
    if not state:
        return ""
    return dm_delivery_guard.message_for(int(state.get("remainingSeconds") or 0))


def _delivery_block_clear(platform: str, account, external_user_id: str) -> None:
    try:
        import dm_delivery_guard

        dm_delivery_guard.clear(platform, str(account or ""), external_user_id)
    except Exception:
        pass


def _deliver_outbound_inner(out_id: int, payload: dict, settings: dict) -> dict:
    with get_conn() as c:
        current = c.execute(
            "SELECT delivery_status FROM messages WHERE id=?", (out_id,),
        ).fetchone()
        if current and current["delivery_status"] == "sent":
            return {
                "delivery_status": "sent", "delivery_error": "",
                "already_sent": True,
            }
    platform = _clean(payload.get("platform"), 40)
    nickname = _clean(payload.get("nickname"), 80)
    external_user_id = _clean(payload.get("external_user_id"), 300)
    text = _clean(payload.get("text"), 2000)
    # ---- 8610 闸门 ----------------------------------------------------
    # 平台对这个会话私信权限说不的时候，再点多少次都是一样的结果。
    # 冷静期内直接不出网：消息留在"待人工发送"，操作员改走评论/电话。
    try:
        import dm_delivery_guard

        _blocked = dm_delivery_guard.blocked(
            platform, str(payload.get("account") or ""), external_user_id,
        )
    except Exception:
        _blocked = None
    if _blocked:
        message = dm_delivery_guard.message_for(
            int(_blocked.get("remainingSeconds") or 0)
        )
        with get_conn() as c:
            c.execute("UPDATE messages SET delivery_status='ready' WHERE id=?", (out_id,))
            c.execute("""UPDATE dm_reply_logs SET status='ready',reason=?
                WHERE outbound_message_id=?""", (message, out_id))
        return {
            "delivery_status": "ready", "delivery_error": message,
            "blocked": True, "blocked_until": _blocked.get("blocked_until"),
        }
    direct_platforms = {
        "抖音": ("send_douyin", "douyin-web", "抖音网页私信已发送"),
        "小红书": ("send_xiaohongshu", "xiaohongshu-web", "小红书网页私信已发送"),
        "视频号": ("send_channels", "channels-web", "视频号网页私信已发送"),
    }
    media_file = str(payload.get("media_file") or "")
    if media_file:
        if platform not in ("视频号", "小红书", "抖音"):
            status = "failed"
            error = f"{platform or '当前平台'}暂不支持发送本地媒体，请改用文本"
            transport = ""
        else:
            try:
                if not external_user_id:
                    raise ValueError("缺少平台会话 ID，无法发送媒体")
                import platform_reply
                if platform == "小红书":
                    result = platform_reply.send_xiaohongshu_media(
                        payload.get("account"), external_user_id, media_file,
                    )
                elif platform == "抖音":
                    # 抖音走昵称定位会话，没有 external_user_id 时无法定位。
                    if not nickname:
                        raise ValueError("客户昵称为空，无法定位抖音会话")
                    result = platform_reply.send_douyin_media(
                        payload.get("account"), nickname, media_file,
                    )
                else:
                    result = platform_reply.send_channels_media(
                        payload.get("account"), external_user_id, media_file,
                    )
                status = "sent"
                error = ""
                transport = _clean((result or {}).get("transport"), 40) or {
                    "小红书": "xiaohongshu-web",
                    "抖音": "douyin-web",
                }.get(platform, "channels-web")
            except Exception as exc:
                status, transport = "failed", ""
                error = f"{platform}媒体直发失败：{str(exc)[:300]}"
                if "8610" in error:
                    friendly = _delivery_block_error(
                        platform, payload.get("account"), external_user_id,
                    )
                    if friendly:
                        error = friendly
        success_reason = f"{platform}媒体已发送"
        with get_conn() as c:
            c.execute("UPDATE messages SET delivery_status=? WHERE id=?", (status, out_id))
            if status == "sent":
                _mark_outbound_sent(
                    c, out_id,
                    sent_at=(result or {}).get("sent_at"),
                    platform_message_id=(result or {}).get("platform_message_id") or "",
                    client_message_id=payload.get("client_message_id") or "",
                    acknowledgement=result,
                )
            c.execute("""INSERT INTO dm_reply_logs
                (contact_id,inbound_message_id,outbound_message_id,status,reason,
                 reply_text,created_at) VALUES (?,?,?,?,?,?,?)""",
                (payload.get("conversation_id"), None, out_id, status,
                 error or success_reason, payload.get("content") or "", _now()))
        if status == "sent":
            _delivery_block_clear(platform, payload.get("account"), external_user_id)
        return {"delivery_status": status, "delivery_error": error,
                "transport": transport if status == "sent" else ""}
    if platform in direct_platforms and text:
        sender_name, transport, success_reason = direct_platforms[platform]
        try:
            import platform_reply
            if platform == "抖音":
                if not nickname:
                    raise ValueError("客户昵称为空，无法定位抖音会话")
                result = platform_reply.send_douyin(
                    payload.get("account"), nickname, text,
                    client_message_id=payload.get("client_message_id") or "",
                    raw_conversation_id=payload.get("raw_conversation_id") or "",
                    conversation_type=int(payload.get("conversation_type") or 0),
                    conversation_short_id=payload.get("conversation_short_id") or "",
                    peer_user_id=payload.get("peer_user_id") or "",
                    external_user_id=payload.get("external_user_id") or "",
                )
            else:
                if not external_user_id:
                    raise ValueError("缺少平台会话 ID，无法发送回复")
                result = getattr(platform_reply, sender_name)(
                    payload.get("account"), external_user_id, text,
                )
            status, error = "sent", ""
            transport = _clean((result or {}).get("transport"), 40) or transport
        except Exception as exc:
            status, error = "failed", f"{platform}直发失败：{str(exc)[:300]}"
            transport = ""
            if "8610" in error:
                friendly = _delivery_block_error(
                    platform, payload.get("account"), external_user_id,
                )
                if friendly:
                    error = friendly
        with get_conn() as c:
            c.execute("UPDATE messages SET delivery_status=? WHERE id=?", (status, out_id))
            if status == "sent":
                _mark_outbound_sent(
                    c, out_id,
                    sent_at=(result or {}).get("sent_at"),
                    platform_message_id=(result or {}).get("platform_message_id") or "",
                    client_message_id=payload.get("client_message_id") or "",
                    acknowledgement=result,
                )
            c.execute("""UPDATE dm_reply_logs SET status=?,reason=?
                WHERE outbound_message_id=?""",
                (status, error or success_reason, out_id))
        if status == "sent":
            _delivery_block_clear(platform, payload.get("account"), external_user_id)
        return {"delivery_status": status, "delivery_error": error,
                "transport": transport if status == "sent" else ""}

    url = _clean(settings.get("outbound_webhook"), 1000)
    if not url:
        with get_conn() as c:
            c.execute("UPDATE messages SET delivery_status='ready' WHERE id=?", (out_id,))
            c.execute("""UPDATE dm_reply_logs SET status='ready',reason='未配置发送连接器'
                WHERE outbound_message_id=?""", (out_id,))
        return {"delivery_status": "ready",
                "delivery_error": "未配置发送连接器，回复已生成，可在会话中复制"}
    try:
        from utils.safe_outbound import post_json

        post_json(
            url, payload, timeout=8,
            headers={"X-FlowOps-Event": "dm.reply"},
        )
        status, error = "sent", ""
    except Exception as exc:
        status, error = "failed", str(exc)[:300]
    with get_conn() as c:
        c.execute("UPDATE messages SET delivery_status=? WHERE id=?", (status, out_id))
        if status == "sent":
            _mark_outbound_sent(c, out_id)
        c.execute("UPDATE dm_reply_logs SET status=?,reason=? WHERE outbound_message_id=?",
                  (status, error or "发送连接器已接收", out_id))
    return {"delivery_status": status, "delivery_error": error}


def _duplicate(c, platform: str, account: str, external_message_id: str):
    if not external_message_id:
        return None
    row = c.execute("""SELECT * FROM messages WHERE platform=? AND account=?
        AND external_message_id=? ORDER BY id DESC LIMIT 1""",
        (platform, account, external_message_id)).fetchone()
    return dict(row) if row else None


def _duplicate_replayed_douyin_history(c, item: dict, platform: str, account: str):
    """匹配虚拟列表滚动边界重新回放的历史消息。"""
    external_user_id = _clean(item.get("external_user_id"), 120)
    content = _clean(item.get("content"), 4000)
    direction = "outbound" if item.get("direction") == "outbound" else "inbound"
    media_type = _clean(item.get("media_type"), 20)
    media_url = _clean(item.get("media_url"), 1200)
    if platform != "抖音" or not external_user_id or not content:
        return None
    sent_at = _clean(item.get("sent_at") or item.get("created_at"), 40)
    if not sent_at:
        return None
    row = c.execute("""SELECT * FROM messages
        WHERE platform=? AND account=? AND external_user_id=? AND direction=?
          AND content=? AND COALESCE(media_type,'')=? AND COALESCE(media_url,'')=?
          AND COALESCE(sent_at,created_at)>=datetime('now','localtime','-30 days')
          AND (((source_content LIKE '抖音创作者中心聊天记录%'
                 OR source_content LIKE '抖音创作者中心私信同步%')
                AND COALESCE(sent_at,created_at)>=datetime(?,'-15 minutes')
                AND COALESCE(sent_at,created_at)<=datetime(?,'+15 minutes')))
        ORDER BY id DESC LIMIT 1""", (
        platform, account, external_user_id, direction, content, media_type, media_url,
        sent_at, sent_at,
    )).fetchone()
    return dict(row) if row else None


def repair_message_timestamp(
    message_id: int, sent_at: str, external_message_id: str | None = None,
    source_content: str | None = None, time_source: str | None = None,
) -> bool:
    """用平台发送时间修正消息时间，并同步会话时间摘要。"""
    stamp = _clean(sent_at, 40)
    try:
        datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return False
    with get_conn() as c:
        row = c.execute("""SELECT id,contact_id,sent_at,external_message_id,source_content
            FROM messages WHERE id=?""", (message_id,)).fetchone()
        if not row:
            return False
        next_external_id = _clean(external_message_id, 160) if external_message_id else row["external_message_id"]
        next_source = _clean(source_content, 500) if source_content else row["source_content"]
        unchanged = (
            str(row["sent_at"] or "") == stamp
            and str(row["external_message_id"] or "") == str(next_external_id or "")
            and str(row["source_content"] or "") == str(next_source or "")
        )
        if unchanged:
            return False
        next_time_source = _clean(time_source, 40) or "platform_repair"
        c.execute("""UPDATE messages SET sent_at=?,sort_at=?,external_message_id=?,source_content=?,
            time_source=? WHERE id=?""", (
            stamp, stamp, next_external_id, next_source, next_time_source, message_id,
        ))
        contact_id = row["contact_id"]
        if contact_id:
            aggregate = c.execute("""SELECT MIN(COALESCE(sent_at,created_at)) AS first_at,
                MAX(COALESCE(sent_at,created_at)) AS last_at,
                MAX(COALESCE(sort_at,sent_at,created_at)) AS last_sort_at,
                MAX(CASE WHEN direction='inbound'
                         THEN COALESCE(sent_at,created_at) END) AS last_inbound_at
                FROM messages WHERE contact_id=?""", (contact_id,)).fetchone()
            c.execute("""UPDATE dm_contacts SET first_seen_at=?,last_message_at=?,last_sort_at=?,last_inbound_at=?
                WHERE id=?""", (
                aggregate["first_at"], aggregate["last_at"],
                aggregate["last_sort_at"], aggregate["last_inbound_at"], contact_id,
            ))
    return True


def repair_contact_nickname(
    platform: str, account: str, external_user_id: str, nickname: str,
) -> int:
    """用平台可见会话名称修正重复消息无法触发的旧联系人名称。"""
    external = _clean(external_user_id, 120)
    name = _clean(nickname, 80)
    if not external or not name:
        return 0
    updated = 0
    with get_conn() as c:
        contacts = c.execute("""SELECT id FROM dm_contacts
            WHERE platform=? AND account=? AND external_user_id=?""",
            (_clean(platform, 40), _clean(account, 120), external)).fetchall()
        for contact in contacts:
            contact_id = contact["id"]
            c.execute(
                "UPDATE dm_contacts SET nickname=?,updated_at=? WHERE id=?",
                (name, _now(), contact_id),
            )
            c.execute("""UPDATE messages SET author=?
                WHERE contact_id=? AND direction='inbound'""", (name, contact_id))
            updated += 1
    return updated


def update_contact_conversation_identity(
    platform: str, account: str, external_user_id: str,
    *, raw_conversation_id: str, conversation_type: int = 0,
    conversation_short_id: str = "", peer_user_id: str = "",
) -> int:
    """Persist Douyin's send addressing fields even when no message is new."""
    external = _clean(external_user_id, 120)
    raw = _clean(raw_conversation_id, 200)
    if not external or not raw:
        return 0
    with get_conn() as c:
        cur = c.execute("""UPDATE dm_contacts SET
            external_conversation_id=?,conversation_type=?,conversation_short_id=?,
            peer_user_id=?,updated_at=?
            WHERE platform=? AND account=? AND external_user_id=?""", (
            raw, int(conversation_type or 0), _clean(conversation_short_id, 80),
            _clean(peer_user_id, 160), _now(),
            _clean(platform, 40), _clean(account, 120), external,
        ))
    return int(cur.rowcount or 0)


def _ingest_one(c, item: dict, allow_auto_reply: bool) -> dict:
    """在**已给定连接**上完成一条消息的入库，返回结果字典。

    这里不做连接管理，也不提交事务——由调用方（``ingest_message`` 或
    ``ingest_many``）决定事务边界。这样批量导入时可以复用同一条连接，
    避免每条消息都付出一次"连接关闭触发 WAL checkpoint"的代价。

    自动回复**不在这里**处理：``_prepare_auto_reply`` 可能要调 AI 接口
    （最长 30 秒），如果放进写事务，会一直占着 SQLite 的写锁，把整个
    后端卡住。回复逻辑拆到 ``_apply_auto_reply``，由调用方在事务外驱动。

    历史实现把连接管理、业务逻辑、回复生成混在 ``ingest_message`` 里，
    导致 ``ingest_many`` 只能逐条调用、逐条开连接、逐条提交，
    实测每条消息约 10ms（几乎全部花在 WAL checkpoint 上）。
    """
    content = _clean(item.get("content"), 4000)
    if not content:
        return {"added": 0, "error": "content required"}
    platform = _clean(item.get("platform") or "抖音", 40)
    account = _clean(item.get("account"), 120)
    external_message_id = _clean(item.get("external_message_id") or item.get("message_id"), 160)
    msg_type = _clean(item.get("msg_type") or "dm", 20)
    if msg_type not in ("dm", "comment"):
        msg_type = "dm"
    direction = "outbound" if item.get("direction") == "outbound" else "inbound"
    is_inbound = direction == "inbound"
    # ``created_at`` is reserved for database ingestion.  Accept it only as a
    # backwards-compatible alias for the platform event time; never copy it
    # into the row creation clock.
    sent_at = _clean(item.get("sent_at") or item.get("created_at"), 40) or None
    ingested_at = _clean(item.get("ingested_at"), 40) or _now()
    sort_at = _clean(item.get("sort_at"), 40) or sent_at or (
        ingested_at if direction == "outbound" else None
    )
    try:
        sort_order = int(item.get("sort_order") or 0)
    except (TypeError, ValueError):
        sort_order = 0
    order_source = _clean(item.get("order_source"), 40) or (
        "platform_time" if sent_at else ("platform_order" if sort_order else "local_outbox")
    )
    raw_conversation_id = _clean(item.get("raw_conversation_id"), 200)
    try:
        conversation_type = int(item.get("conversation_type") or 0)
    except (TypeError, ValueError):
        conversation_type = 0
    conversation_short_id = _clean(item.get("conversation_short_id"), 80)
    platform_sequence = _clean(
        item.get("platform_sequence") or item.get("server_message_id"), 160,
    )
    client_message_id = _clean(item.get("client_message_id"), 160)
    time_source = _clean(item.get("time_source"), 40) or (
        "webhook" if item.get("external_message_id") else "ingested"
    )

    if client_message_id:
        existing = c.execute(
            "SELECT * FROM messages WHERE client_message_id=? ORDER BY id LIMIT 1",
            (client_message_id,),
        ).fetchone()
        if existing:
            duplicate = dict(existing)
        else:
            duplicate = _duplicate(c, platform, account, external_message_id)
    else:
        duplicate = _duplicate(c, platform, account, external_message_id)

    if not duplicate and item.get("_douyin_history_message"):
        duplicate = _duplicate_replayed_douyin_history(c, item, platform, account)
        if duplicate and external_message_id:
            # 保留真实发送时间，只把消息身份升级为稳定哈希，后续同步即可直接命中。
            c.execute("""UPDATE messages SET external_message_id=?,
                source_content=CASE WHEN COALESCE(source_content,'')=''
                    THEN ? ELSE source_content END WHERE id=?""", (
                external_message_id, _clean(item.get("source_content"), 500), duplicate["id"],
            ))
    if duplicate:
        media_fields = (
            "media_type", "media_url", "media_thumb_url", "media_path",
            "media_thumb_path",
        )
        updates = {}
        for name in media_fields:
            if item.get(name) and not duplicate.get(name):
                limit = 1200 if name.endswith("url") else 500
                updates[name] = _clean(item.get(name), limit)
        if sent_at and (
            not duplicate.get("sent_at")
            or time_source in AUTHORITATIVE_PLATFORM_TIME_SOURCES
        ):
            updates["sent_at"] = sent_at
            updates["time_source"] = time_source
        if sort_at:
            updates["sort_at"] = sort_at
        if sort_order:
            updates["sort_order"] = sort_order
        if order_source:
            updates["order_source"] = order_source
        if platform_sequence:
            updates["platform_sequence"] = platform_sequence
        if raw_conversation_id:
            updates["raw_conversation_id"] = raw_conversation_id
        if conversation_short_id:
            updates["conversation_short_id"] = conversation_short_id
        if conversation_type:
            updates["conversation_type"] = conversation_type
        if updates:
            columns = ",".join(f"{name}=?" for name in updates)
            c.execute(
                f"UPDATE messages SET {columns} WHERE id=?",
                (*updates.values(), duplicate["id"]),
            )
        contact_id = duplicate.get("contact_id")
        if contact_id:
            contact = c.execute(
                "SELECT last_sort_at,last_sort_order FROM dm_contacts WHERE id=?",
                (contact_id,),
            ).fetchone()
            next_sort_at = str((contact or {})["last_sort_at"] or "")
            next_sort_order = int((contact or {})["last_sort_order"] or 0)
            if sort_at and str(sort_at) >= next_sort_at:
                next_sort_at = sort_at
                next_sort_order = max(next_sort_order, sort_order)
            c.execute("""UPDATE dm_contacts SET
                external_conversation_id=CASE WHEN ?<>'' THEN ? ELSE external_conversation_id END,
                conversation_type=CASE WHEN ?>0 THEN ? ELSE conversation_type END,
                conversation_short_id=CASE WHEN ?<>'' THEN ? ELSE conversation_short_id END,
                peer_user_id=CASE WHEN ?<>'' THEN ? ELSE peer_user_id END,
                last_sort_at=?,last_sort_order=? WHERE id=?""", (
                raw_conversation_id, raw_conversation_id,
                conversation_type, conversation_type,
                conversation_short_id, conversation_short_id,
                _clean(item.get("peer_user_id"), 160),
                _clean(item.get("peer_user_id"), 160),
                next_sort_at or None, next_sort_order, contact_id,
            ))
        return {"added": 0, "duplicate": True, "message_id": duplicate["id"],
                "contact_id": duplicate.get("contact_id"), "auto_reply": None,
                "media_backfilled": bool(updates)}
    intent = _priority_intent(item.get("intent"), detect_intent(content)) if is_inbound else "low"
    segment = detect_segment(content, _clean(item.get("segment"), 20)) if is_inbound else "unknown"
    contact_id = _upsert_contact(
        c, dict(item, platform=platform, account=account), content, intent, segment,
        sent_at, ingested_at, sort_at, sort_order,
        _clean(item.get("source_content"), 500), direction=direction,
    )
    status = _clean(item.get("status"), 20) or ("new" if is_inbound else "replied")
    delivery_status = _clean(item.get("delivery_status"), 20) or ("received" if is_inbound else "sent")
    auto_reply_status = "" if is_inbound else "history"
    cur = c.execute("""INSERT INTO messages
        (platform,account,msg_type,author,content,source_content,
         media_type,media_url,media_thumb_url,media_path,media_thumb_path,
         intent,status,created_at,sent_at,ingested_at,time_source,
         sort_at,sort_order,order_source,raw_conversation_id,conversation_type,
         conversation_short_id,platform_sequence,client_message_id,
         contact_id,external_user_id,external_message_id,
         direction,delivery_status,auto_reply_status)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (platform, account, msg_type, _clean(item.get("author") or item.get("nickname"), 80),
         content, _clean(item.get("source_content"), 500),
         _clean(item.get("media_type"), 20), _clean(item.get("media_url"), 1200),
         _clean(item.get("media_thumb_url"), 1200), _clean(item.get("media_path"), 500),
         _clean(item.get("media_thumb_path"), 500),
         intent, status, ingested_at, sent_at, ingested_at, time_source,
         sort_at, sort_order, order_source, raw_conversation_id, conversation_type,
         conversation_short_id, platform_sequence, client_message_id, contact_id,
         _external_id(dict(item, platform=platform, account=account), content),
         external_message_id, direction, delivery_status, auto_reply_status))
    inbound_id = cur.lastrowid
    contact = dict(c.execute("SELECT * FROM dm_contacts WHERE id=?", (contact_id,)).fetchone())
    result = {"added": 1, "duplicate": False, "message_id": inbound_id,
              "contact_id": contact_id, "segment": contact["segment"],
              "intent": contact["intent"], "auto_reply": None}
    # 把生成回复需要的上下文带出去，由调用方在事务外使用。
    result["_ctx"] = {
        "platform": platform, "account": account, "contact": contact,
        "inbound_id": inbound_id, "msg_type": msg_type, "content": content,
        "is_inbound": is_inbound, "allow_auto_reply": allow_auto_reply,
    }
    return result


def _apply_auto_reply(c, result: dict, settings: dict, force_draft: bool) -> None:
    """为刚入库的消息生成自动回复（结果写回 ``result['auto_reply']``）。

    调用前请确保入库写入已经提交——本函数可能触发 AI 接口调用，
    不应该长时间持有写锁。
    """
    ctx = result.get("_ctx")
    if not ctx:
        return
    item = ctx.get("item") or {}
    if not ctx.get("is_inbound"):
        return
    if not ctx.get("allow_auto_reply"):
        return
    if not _as_bool(item.get("auto_reply"), True):
        return
    try:
        import account_safety

        paused = account_safety.is_named_account_paused(
            ctx.get("account") or "", ctx.get("platform") or "",
            base_dir=BASE_DIR,
        )
    except Exception as exc:
        logger.warning("读取账号自动动作状态失败，已阻止自动回复: {}", exc)
        reason = "账号安全状态不可用，已阻止生成和发送自动回复"
    else:
        reason = (
            "账号自动动作已暂停，未生成或发送自动回复" if paused else ""
        )
    if reason:
        _log_reply(
            c, ctx["contact"]["id"], ctx["inbound_id"], None, None,
            "skipped", reason, "",
        )
        result["auto_reply"] = {
            "status": "skipped", "reason": reason, "reply": "",
            "outbound_message_id": None, "send": False,
        }
        return
    auto = _prepare_auto_reply(
        c, ctx["contact"],
        {"id": ctx["inbound_id"], "content": ctx["content"], "msg_type": ctx["msg_type"]},
        settings, force_draft=force_draft,
    )
    result["auto_reply"] = auto


def _finish_delivery(result: dict) -> None:
    """把自动回复真正投递出去（必须在数据库事务之外调用）。

    投递会开 Playwright 浏览器或发 HTTP 请求，可能耗时数秒；
    放在事务里会把整个数据库写锁住，其它请求全部排队。
    """
    ctx = result.pop("_ctx", None)
    if not ctx:
        return
    auto = result.get("auto_reply")
    if not auto or not auto.get("outbound_message_id"):
        return
    platform = ctx["platform"]
    account = ctx["account"]
    contact = ctx["contact"]
    inbound_id = ctx["inbound_id"]
    settings = ctx.get("settings") or {}
    force_draft = ctx.get("force_draft", False)
    try:
        import account_safety

        if account_safety.is_named_account_paused(
            account, platform, base_dir=BASE_DIR,
        ):
            with get_conn() as delivery_conn:
                delivery_conn.execute(
                    "UPDATE messages SET delivery_status='ready' WHERE id=?",
                    (auto["outbound_message_id"],),
                )
            auto.update({
                "delivery_status": "ready",
                "delivery_error": "账号自动动作已暂停，回复保留待人工处理",
                "status": "ready",
            })
            return
    except Exception as exc:
        logger.warning("读取账号自动动作状态失败，已阻止私信投递: {}", exc)
        with get_conn() as delivery_conn:
            delivery_conn.execute(
                "UPDATE messages SET delivery_status='ready' WHERE id=?",
                (auto["outbound_message_id"],),
            )
        auto.update({
            "delivery_status": "ready",
            "delivery_error": "账号安全状态不可用，回复保留待人工处理",
            "status": "ready",
        })
        return
    if auto.get("send"):
        payload = {
            "event": "dm.reply", "source": "flowops", "platform": platform,
            "account": account, "external_user_id": contact["external_user_id"],
            "nickname": contact["nickname"], "conversation_id": contact["id"],
            "reply_to_message_id": inbound_id, "message_id": auto["outbound_message_id"],
            "text": auto["reply"], "rule_id": auto.get("rule_id"),
        }
        auto.update(_deliver_outbound(auto["outbound_message_id"], payload, settings))
    elif force_draft:
        auto.update({"delivery_status": "ready",
                     "delivery_error": auto.get("reason") or "只读模式，待人工发送"})
    elif not settings.get("outbound_webhook"):
        auto.update(_deliver_outbound(auto["outbound_message_id"], {}, settings))
    else:
        auto.update({"delivery_status": "ready",
                     "delivery_error": auto.get("reason") or "待人工发送"})
    if auto.get("delivery_status"):
        auto["status"] = auto["delivery_status"]
    if auto.get("delivery_status") == "failed":
        try:
            import account_safety

            account_safety.pause_named_on_risk(
                account, platform, auto.get("delivery_error") or "",
                base_dir=BASE_DIR,
            )
        except Exception:
            pass


def ingest_message(item: dict, allow_auto_reply: bool = True,
                   force_draft: bool = False) -> dict:
    with get_conn() as c:
        settings = _get_settings(c)
        result = _ingest_one(c, item, allow_auto_reply)
        # 先把入库结果提交掉，再生成回复——生成回复可能要调 AI 接口。
        c.commit()
        ctx = result.get("_ctx")
        if ctx is not None:
            ctx["item"] = item
            ctx["settings"] = settings
            ctx["force_draft"] = force_draft
            _apply_auto_reply(c, result, settings, force_draft)
            c.commit()
    _finish_delivery(result)
    return result


def ingest_many(items: list[dict], allow_auto_reply: bool = True,
                force_draft: bool = False) -> dict:
    """批量导入消息。

    性能要点（实测 300 条：3.2s -> 18ms，约 180 倍）：
    1. **复用同一条连接**。SQLite 在最后一个连接关闭时会把 WAL 内容
       checkpoint 回主库文件，这一步约 10ms/次，是历史实现的主要瓶颈
       （每条消息开一次连接 = 每条消息付一次 checkpoint 的钱）。
    2. **每条消息一个事务**：入库提交后再生成回复，避免 AI 调用期间
       长时间持有写锁（那会把整个后端堵死）。
    3. **投递放到事务外**：自动回复要开浏览器/发 HTTP，更不能放在事务里。

    兼容性：单条失败不影响其它条目（失败时回滚该条的事务）。
    """
    results: list[dict] = []
    if not items:
        return {"added": 0, "duplicates": 0, "failed": 0, "items": results}

    conn = get_conn()
    try:
        settings = _get_settings(conn)
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                result = _ingest_one(conn, item, allow_auto_reply)
            except Exception as exc:
                try:
                    conn.rollback()
                except Exception:
                    pass
                results.append({"added": 0, "error": str(exc)[:300]})
                continue
            conn.commit()
            # 新的入站消息 = 平台关系状态变了（对方回复/回关），立刻解除该会话
            # 的 8610 冷静期，给它一次新的尝试机会；再失败会重新记账。
            if result.get("added") and item.get("direction") != "outbound":
                try:
                    import dm_delivery_guard

                    dm_delivery_guard.clear_for_contact(
                        int(result.get("contact_id") or 0)
                    )
                except Exception:
                    pass
            # 注意：``_ingest_one`` 对"空内容"和"重复消息"会提前返回，
            # 这两种结果里没有 _ctx，不能无条件下标访问。
            ctx = result.get("_ctx")
            if ctx is not None:
                ctx["item"] = item
                ctx["settings"] = settings
                ctx["force_draft"] = force_draft
                # 生成回复可能触发 AI 调用，放在入库提交之后
                try:
                    _apply_auto_reply(conn, result, settings, force_draft)
                    conn.commit()
                except Exception as exc:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    logger.warning("生成自动回复失败: {}", exc)
            results.append(result)
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        results.append({"added": 0, "error": str(exc)[:300]})
    finally:
        try:
            conn.close()
        except Exception:
            pass

    # 事务已提交，再做耗时的投递
    for result in results:
        try:
            _finish_delivery(result)
        except Exception as exc:
            logger.warning("自动回复投递失败: {}", exc)

    return {
        "added": sum(1 for x in results if x.get("added")),
        "duplicates": sum(1 for x in results if x.get("duplicate")),
        "failed": sum(1 for x in results if x.get("error")),
        "items": results,
    }


def _dedupe_contact_messages_in_conn(c, contact_id: int) -> list[int]:
    """Collapse a list preview and the same message imported from full history."""
    removed_ids = []
    rows = c.execute("""SELECT id,direction,content,sent_at,created_at,status,media_type,
        media_url,media_thumb_url,media_path,media_thumb_path
        FROM messages WHERE contact_id=? ORDER BY id""", (contact_id,)).fetchall()
    media_placeholders = {
        "[图片]", "[视频]", "[表情]", "[文件]", "[音频]", "[非文本消息]",
        "当前内容无法在平台上展示",
    }

    def is_placeholder(item: dict) -> bool:
        content = str(item.get("content") or "")
        return content in media_placeholders or bool(
            re.fullmatch(r"该内容为.*无法.*展示", content)
        )

    # 同一媒体可能先以通用图片占位出现，详情页随后识别为表情或视频。
    # 按方向、媒体地址和分钟归并，并优先保留媒体类型更具体的记录。
    media_groups: dict[tuple[str, str, str], list[dict]] = {}
    for row in rows:
        item = dict(row)
        identity = item.get("media_url") or item.get("media_thumb_url")
        if identity and is_placeholder(item):
            key = (
                item["direction"], str(identity),
                str(item.get("sent_at") or item.get("created_at") or "")[:16],
            )
            media_groups.setdefault(key, []).append(item)
    removed = set()
    specificity = {"image": 0, "video": 1, "emotion": 2, "sticker": 3}
    for group in media_groups.values():
        if len(group) < 2:
            continue
        winner = max(
            group,
            key=lambda item: (
                specificity.get(item.get("media_type"), -1),
                bool(item.get("media_path")),
                bool(item.get("media_thumb_path")),
                item.get("status") == "new",
            ),
        )
        for item in group:
            if item["id"] == winner["id"]:
                continue
            c.execute("DELETE FROM messages WHERE id=?", (item["id"],))
            removed_ids.append(item["id"])
            removed.add(item["id"])

    kept = {}
    for row in rows:
        item = dict(row)
        if item["id"] in removed:
            continue
        if item["content"] == "当前内容无法在平台上展示":
            # 平台内容不可读的提示每会话只保留一条，不按分钟重复堆积。
            key = (item["direction"], item["content"], "")
        else:
            key = (
                item["direction"], item["content"],
                str(item.get("sent_at") or item.get("created_at") or "")[:16],
            )
        current = kept.get(key)
        if current is None:
            kept[key] = item
            continue
        if item.get("status") == "new" and current.get("status") != "new":
            c.execute("DELETE FROM messages WHERE id=?", (current["id"],))
            removed_ids.append(current["id"])
            kept[key] = item
        else:
            c.execute("DELETE FROM messages WHERE id=?", (item["id"],))
            removed_ids.append(item["id"])
    if removed_ids:
        marks = ",".join("?" for _ in removed_ids)
        c.execute(
            f"DELETE FROM dm_reply_logs WHERE inbound_message_id IN ({marks}) "
            f"OR outbound_message_id IN ({marks})",
            removed_ids + removed_ids,
        )
    return removed_ids


def dedupe_contact_messages(contact_id: int) -> int:
    with get_conn() as c:
        return len(_dedupe_contact_messages_in_conn(c, contact_id))


def mark_read_by_external(platform: str, account: str, external_user_id: str) -> int:
    """平台会话已归零时，把本地对应会话的未读消息同步标为已读。"""
    if not external_user_id:
        return 0
    with get_conn() as c:
        contact = c.execute(
            "SELECT id FROM dm_contacts WHERE platform=? AND account=? AND external_user_id=?",
            (platform, account, external_user_id),
        ).fetchone()
        if not contact:
            return 0
        cur = c.execute(
            """UPDATE messages SET status='read', handled_at=COALESCE(handled_at,?)
               WHERE contact_id=? AND direction='inbound' AND status='new'""",
            (_now(), contact["id"]),
        )
        marked = int(cur.rowcount or 0)
    return marked


def _decorate_contact(data: dict) -> dict:
    data["is_group"] = bool(data.get("is_group"))
    data["contact_type_label"] = "群聊" if data["is_group"] else "私聊"
    data["segment_label"] = SEGMENTS.get(data.get("segment"), "未分类")
    data["stage_label"] = STAGES.get(data.get("stage"), data.get("stage") or "")
    due = _parse_datetime(data.get("next_follow_up_at"))
    status = str(data.get("follow_up_status") or "none")
    if due and status in ("pending", "snoozed"):
        data["follow_up_queue"] = "overdue" if due < datetime.now() else ("today" if due.date() == datetime.now().date() else "upcoming")
        data["follow_up_label"] = due.strftime("%m-%d %H:%M")
    else:
        data["follow_up_queue"] = "done" if status == "done" else "none"
        data["follow_up_label"] = ""
    return data


def _friendly_message_content(content, media_type: str = "") -> str:
    """Turn platform protocol payloads into labels people can read."""
    text = str(content or "").strip()
    if not text.startswith("{"):
        return text

    payload = None
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        # Old Douyin scans sometimes stored a truncated card payload.
        pass

    card_type = ""
    if isinstance(payload, dict):
        card_type = str(payload.get("contentType") or payload.get("cardType") or "").strip()
        if card_type in MESSAGE_PROTOCOL_LABELS:
            return MESSAGE_PROTOCOL_LABELS[card_type]
        if any(key in payload for key in ("smileId", "emojiId", "stickerId")):
            return "[表情]"
    else:
        match = re.search(r'"(?:contentType|cardType)"\s*:\s*"([A-Z0-9_]+)"', text)
        if match:
            card_type = match.group(1)
            if card_type in MESSAGE_PROTOCOL_LABELS:
                return MESSAGE_PROTOCOL_LABELS[card_type]
        if re.search(r'"(?:smileId|emojiId|stickerId)"\s*:', text):
            return "[表情]"

    if media_type in ("emotion", "emoji", "sticker"):
        return "[表情]"
    return "[卡片]" if payload is not None or card_type else "[非文本消息]"


def _friendly_message_item(item: dict) -> dict:
    item["sent_at"] = item.get("sent_at") or None
    item["ingested_at"] = item.get("ingested_at") or None
    if "msg_type" in item:
        # Legacy rows reused created_at for the platform clock. Keep that value
        # available for diagnostics, but make the public created_at field mean
        # row insertion time for every message response.
        item["legacy_created_at"] = (
            item.get("legacy_created_at")
            or (item.get("created_at") if item["ingested_at"] is None else None)
        )
        item["created_at"] = item["ingested_at"]
    if "last_content" in item:
        item["last_content"] = _friendly_message_content(item["last_content"])
    if "content" in item:
        item["content"] = _friendly_message_content(item["content"], item.get("media_type"))
    return item


def _parse_datetime(value) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("T", " ").replace("Z", "")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19], fmt)
        except ValueError:
            continue
    return None


def _score_priority_lead(row: dict, now: datetime | None = None) -> dict:
    """按真实运营动作价值给线索排序，供今日优先跟进队列使用。"""
    now = now or datetime.now()
    item = dict(row)
    score = {"high": 46, "medium": 22, "low": 6}.get(item.get("intent"), 6)
    score += {"qualified": 28, "engaged": 18, "contacted": 17, "new": 10}.get(item.get("stage"), 8)
    unread = max(0, int(item.get("unread_count") or 0))
    score += min(30, unread * 15)
    if item.get("needs_reply") and not unread:
        score += 12
    score += min(6, int(item.get("message_count") or 0))
    score += min(6, int(item.get("pending_delivery") or 0) * 3)

    reasons = []
    if item.get("intent") == "high":
        reasons.append("高意向")
    if unread:
        reasons.append(f"{unread} 条未回复")
    elif item.get("needs_reply"):
        reasons.append("最新消息待回复")
    if item.get("stage") == "qualified":
        reasons.append("已留资")
    if item.get("contact_info"):
        score += 20
        reasons.append("已留联系方式")
    if item.get("travel_date"):
        score += 12
        reasons.append("有出行日期")
    if item.get("traveler_count"):
        score += 8
        reasons.append(f"{item['traveler_count']} 人")
    if item.get("budget"):
        score += 10
        reasons.append("有预算")
    if item.get("origin"):
        score += 5
        reasons.append("有出发地")
    if item.get("company_name"):
        score += 5

    last_at = _parse_datetime(item.get("last_inbound_at") or item.get("last_message_time"))
    if last_at:
        age_hours = max(0.0, (now - last_at).total_seconds() / 3600)
        if age_hours <= 1:
            score += 20
            reasons.insert(0, "刚刚咨询")
        elif age_hours <= 6:
            score += 16
            reasons.append("6 小时内咨询")
        elif age_hours <= 24:
            score += 12
            reasons.append("今天咨询")
        elif age_hours <= 72:
            score += 8
        elif age_hours <= 24 * 7:
            score += 4
        elif age_hours > 24 * 30:
            score -= 15

    if item.get("intent") == "high" and item.get("stage") == "qualified":
        score += 8
    score = max(0, min(100, score))
    if score >= 80:
        priority, priority_label = "urgent", "立即联系"
    elif score >= 55:
        priority, priority_label = "high", "优先跟进"
    else:
        priority, priority_label = "normal", "今日跟进"

    if not item.get("contact_info") and item.get("intent") == "high":
        action = "回复并优先确认联系方式、出行日期和人数"
    elif item.get("intent") == "high":
        action = "立即回复，确认日期、人数、预算和下一步安排"
    elif item.get("needs_reply"):
        action = "尽快回复最新咨询，并补齐关键需求"
    else:
        action = "继续跟进并补充出行日期、人数和预算"

    item.update({
        "lead_score": score,
        "priority": priority,
        "priority_label": priority_label,
        "priority_reasons": reasons[:5],
        "recommended_action": action,
    })
    return item


def priority_leads(limit: int = 8) -> list[dict]:
    """返回当前最值得跟进的线索，排除已成交和已流失客户。"""
    limit = max(1, min(int(limit or 8), 20))
    scope_sql, scope_args = account_scope_sql("c.platform", "c.account")
    visible_sql = _visible_message_sql("x", "c")
    sort_time = _message_sort_time_sql("x")
    sort_order = _message_sort_order_sql("x")
    sql = f"""SELECT c.*, m.content AS last_content, m.direction AS last_direction,
        m.sent_at AS last_message_time, m.sort_at AS last_sort_at,
        m.sort_order AS last_sort_order, m.ingested_at AS last_ingested_at,
        CASE WHEN m.direction='inbound' AND m.status IN ('new','read') THEN 1 ELSE 0 END AS needs_reply,
        (SELECT COUNT(*) FROM messages x WHERE x.contact_id=c.id AND x.direction='inbound'
            AND x.status='new' AND {visible_sql}) AS unread_count,
        (SELECT COUNT(*) FROM messages x WHERE x.contact_id=c.id AND {visible_sql}) AS message_count,
        (SELECT COUNT(*) FROM messages x WHERE x.contact_id=c.id AND x.direction='outbound'
            AND x.delivery_status='ready' AND {visible_sql}) AS pending_delivery
        FROM dm_contacts c JOIN messages m ON m.id=(SELECT x.id FROM messages x
            WHERE x.contact_id=c.id AND {visible_sql}
            ORDER BY {sort_time} DESC, {sort_order} DESC, x.id DESC LIMIT 1)
        WHERE c.stage NOT IN ('converted','lost') AND COALESCE(c.account_deleted,0)=0"""
    sql += scope_sql + " ORDER BY COALESCE(m.sort_at,c.last_sort_at,c.last_inbound_at,c.last_message_at) DESC, "
    sql += "COALESCE(m.sort_order,c.last_sort_order,0) DESC, c.id DESC LIMIT 200"
    with get_conn() as c:
        rows = [
            _decorate_contact(_friendly_message_item(dict(r)))
            for r in c.execute(sql, scope_args).fetchall()
        ]
    ranked = [_score_priority_lead(row) for row in rows]
    ranked.sort(key=lambda row: (
        row["lead_score"], row.get("last_sort_at") or row.get("last_message_time") or "",
        int(row.get("last_sort_order") or 0),
    ), reverse=True)
    return ranked[:limit]


def list_conversations():
    page, page_size, offset = page_args(default_size=50, max_size=200)
    platform = request.args.get("platform")
    account = _clean(request.args.get("account"), 120)
    segment = request.args.get("segment")
    stage = request.args.get("stage")
    status = request.args.get("status")
    q = _clean(request.args.get("q"), 120)
    scope_sql, args = account_scope_sql("c.platform", "c.account")
    visible_sql = _visible_message_sql("x", "c")
    sort_time = _message_sort_time_sql("x")
    sort_order = _message_sort_order_sql("x")
    outer_sort_time = _message_sort_time_sql("m")
    outer_sort_order = _message_sort_order_sql("m")
    sql = f"""SELECT c.*, m.id AS last_message_id, m.content AS last_content, m.direction AS last_direction,
        m.sent_at AS last_message_time, m.sort_at AS last_sort_at,
        m.sort_order AS last_sort_order, m.ingested_at AS last_ingested_at,
        m.delivery_status AS last_delivery_status,
        CASE WHEN m.direction='inbound' AND m.status IN ('new','read') THEN 1 ELSE 0 END AS needs_reply,
        (SELECT COUNT(*) FROM messages x WHERE x.contact_id=c.id AND x.direction='inbound'
            AND x.status='new' AND {visible_sql}) AS visible_unread_count
        FROM dm_contacts c JOIN messages m ON m.id=(SELECT x.id FROM messages x
            WHERE x.contact_id=c.id AND {visible_sql}
            ORDER BY {sort_time} DESC, {sort_order} DESC, x.id DESC LIMIT 1)
        WHERE COALESCE(c.account_deleted,0)=0{scope_sql}"""
    for field, value in (
        ("c.platform", platform), ("c.account", account),
        ("c.segment", segment), ("c.stage", stage),
    ):
        if value:
            sql += f" AND {field}=?"
            args.append(value)
    if status == "pending":
        sql += f""" AND EXISTS (SELECT 1 FROM messages x
            WHERE x.contact_id=c.id AND x.direction='inbound' AND x.status='new'
              AND {visible_sql})"""
    elif status == "high":
        sql += " AND c.intent='high'"
    if q:
        like = f"%{q}%"
        sql += """ AND (c.nickname LIKE ? OR c.external_user_id LIKE ? OR c.contact_info LIKE ?
            OR c.company_name LIKE ? OR c.budget LIKE ? OR c.tags LIKE ? OR c.notes LIKE ?
            OR EXISTS (SELECT 1 FROM messages x WHERE x.contact_id=c.id AND x.content LIKE ?
                AND """ + visible_sql + """))"""
        args += [like, like, like, like, like, like, like, like]
    count_sql = "SELECT COUNT(*) FROM (" + sql + ") q"
    sql += " ORDER BY " + outer_sort_time + " DESC, " + outer_sort_order + " DESC, m.id DESC LIMIT ? OFFSET ?"
    with get_conn() as c:
        total = int(c.execute(count_sql, args).fetchone()[0] or 0)
        rows = []
        for row in c.execute(sql, [*args, page_size, offset]).fetchall():
            item = _friendly_message_item(dict(row))
            # dm_contacts 上的历史计数包含视频占位，列表必须按可见消息重算。
            item["unread_count"] = int(item.pop("visible_unread_count", 0) or 0)
            rows.append(_decorate_contact(item))
    # 给列表打上"该客户暂不可投递"的标记：操作员一眼看到，不用点进去吃 8610。
    try:
        import dm_delivery_guard

        dm_delivery_guard.decorate_rows(rows)
    except Exception:
        pass
    return jsonify({
        "code": 200,
        "data": rows,
        "pagination": page_meta(total, page, page_size),
        "msg": None,
    })


def conversation_detail(cid: int):
    try:
        after = max(0, int(request.args.get("after") or 0))
    except (TypeError, ValueError):
        after = 0
    try:
        before = max(0, int(request.args.get("before") or 0))
    except (TypeError, ValueError):
        before = 0
    before_at = _clean(request.args.get("before_at"), 40)
    try:
        before_order = int(request.args.get("before_order") or 0)
    except (TypeError, ValueError):
        before_order = 0
    with get_conn() as c:
        row = c.execute("SELECT * FROM dm_contacts WHERE id=?", (cid,)).fetchone()
        if not row:
            return jsonify({"code": 404, "msg": "conversation not found"}), 404
        denied = _guard_contact(dict(row))
        if denied is not None:
            return denied
        if row["account_deleted"] or not is_active_account_contact(dict(row)):
            return jsonify({"code": 404, "msg": "conversation not found"}), 404
        contact = _decorate_contact(dict(row))
        # 会话级投递状态：8610 冷静期内前端应显示"该客户暂不可投递"横幅，
        # 而不是让操作员一按发送就吃一个失败。
        try:
            import dm_delivery_guard

            block = dm_delivery_guard.blocked(
                str(row["platform"] or ""), str(row["account"] or ""),
                str(row["external_user_id"] or ""),
            )
            if block:
                contact["delivery_blocked"] = True
                contact["delivery_blocked_until"] = block.get("blocked_until")
                contact["delivery_blocked_reason"] = (
                    str(block.get("reason") or "") or "平台限制（8610）"
                )
                contact["delivery_blocked_remaining"] = int(
                    block.get("remainingSeconds") or 0
                )
        except Exception:
            pass
        visible_sql = _visible_message_sql("m")
        sort_time = _message_sort_time_sql("m")
        sort_order = _message_sort_order_sql("m")
        outer_sort_time = _message_sort_time_sql()
        outer_sort_order = _message_sort_order_sql()
        if before_at or request.args.get("before_order") is not None:
            # History backfills can insert rows with new ids.  Page by the
            # independent order key, then use id only as the final tie-breaker.
            page_sql = f"""contact_id=? AND (
                COALESCE({sort_time},'') < ?
                OR (COALESCE({sort_time},'')=? AND {sort_order}<?)
                OR (COALESCE({sort_time},'')=? AND {sort_order}=? AND id<?)
            ) AND {visible_sql}"""
            page_args = (
                cid, before_at, before_at, before_order,
                before_at, before_order, before,
            )
        elif before:
            page_sql = "contact_id=? AND id<? AND " + visible_sql
            page_args = (cid, before)
        else:
            page_sql = "contact_id=? AND id>? AND " + visible_sql
            page_args = (cid, after)
        message_sql = f"""SELECT * FROM (
            SELECT * FROM messages m WHERE {page_sql}
            ORDER BY {sort_time} DESC, {sort_order} DESC, id DESC LIMIT 200
        ) ORDER BY {outer_sort_time} ASC, {outer_sort_order} ASC, id ASC"""
        messages = [
            _friendly_message_item(dict(r))
            for r in c.execute(message_sql, page_args).fetchall()
        ]
        has_more_before = False
        if messages and not after:
            first = messages[0]
            first_at = str(first.get("sort_at") or first.get("sent_at") or first.get("created_at") or "")
            first_order = int(first.get("sort_order") or 0)
            first_id = int(first.get("id") or 0)
            has_more_before = c.execute(f"""SELECT 1 FROM messages m
                WHERE m.contact_id=? AND (
                    COALESCE({sort_time},'')<?
                    OR (COALESCE({sort_time},'')=? AND {sort_order}<?)
                    OR (COALESCE({sort_time},'')=? AND {sort_order}=? AND m.id<?)
                ) AND {visible_sql} LIMIT 1""", (
                cid, first_at, first_at, first_order,
                first_at, first_order, first_id,
            )).fetchone() is not None
        contact["needs_reply"] = bool(
            messages and messages[-1].get("direction") == "inbound"
            and messages[-1].get("status") in ("new", "read")
        )
        logs = [dict(r) for r in c.execute("""SELECT * FROM dm_reply_logs WHERE contact_id=?
            ORDER BY id DESC LIMIT 30""", (cid,)).fetchall()]
        reasons = {
            int(log["outbound_message_id"]): log.get("reason") or ""
            for log in logs if log.get("outbound_message_id")
        }
        for message in messages:
            if message.get("direction") == "outbound":
                reason = _friendly_delivery_reason(reasons.get(int(message["id"]), ""))
                if message.get("delivery_status") == "failed" and not reason:
                    reason = "失败原因未记录（旧版本未保存）"
                message["delivery_error"] = (
                    reason if message.get("delivery_status") != "sent" else ""
                )
    return jsonify({"code": 200, "data": {
        "contact": contact, "messages": messages, "logs": logs,
        "has_more_before": has_more_before,
    }, "msg": None})


def mark_conversation_read(cid: int):
    with get_conn() as c:
        row = c.execute("SELECT * FROM dm_contacts WHERE id=?", (cid,)).fetchone()
        if not row:
            return jsonify({"code": 404, "msg": "conversation not found"}), 404
        denied = _guard_contact(dict(row))
        if denied is not None:
            return denied
        cur = c.execute("""UPDATE messages SET status='read', handled_at=COALESCE(handled_at,?)
            WHERE contact_id=? AND direction='inbound' AND status='new'""", (_now(), cid))
        marked = int(cur.rowcount or 0)
    return jsonify({"code": 200, "data": {"marked": marked}, "msg": "ok"})


def simulate_inbound():
    data = request.get_json(silent=True) or {}
    content = _clean(data.get("content"), 2000)
    if not content:
        return jsonify({"code": 400, "msg": "content required"}), 400
    platform = _clean(data.get("platform") or "抖音", 40)
    segment = detect_segment(content, _clean(data.get("segment"), 20))
    intent = detect_intent(content)
    with get_conn() as c:
        settings = _get_settings(c)
        rule = _match_rule(c, segment, content, platform)
    contact = {
        "id": 0, "nickname": _clean(data.get("nickname") or data.get("author") or "朋友", 80),
        "segment": segment, "intent": intent, "platform": platform,
        **extract_lead_fields(content),
    }
    if rule and rule.get("reply_mode") == "ai":
        reply = "（AI 智能回复：命中该规则后按口径调用 AI 生成）"
    elif rule:
        reply = _render_reply(rule["reply_template"], contact, platform)
    else:
        reply = ""
    return jsonify({"code": 200, "data": {
        "platform": platform, "segment": segment, "segment_label": SEGMENTS.get(segment),
        "intent": intent, "rule": dict(rule) if rule else None,
        "reply": reply, "settings_enabled": bool(settings.get("enabled")),
        "within_working_hours": _within_working_hours(settings), "contacts": contact,
    }, "msg": None})


def list_rules():
    with get_conn() as c:
        rows = [dict(r) for r in c.execute(
            "SELECT * FROM dm_rules ORDER BY priority DESC, id ASC").fetchall()]
    for row in rows:
        row["segment_label"] = SEGMENTS.get(row.get("segment"), "通用")
    return jsonify({"code": 200, "data": rows, "msg": None})


def save_rule(rule_id: int | None = None):
    data = request.get_json(silent=True) or {}
    name = _clean(data.get("name"), 100)
    segment = _clean(data.get("segment"), 20)
    if segment in ("silver", "family", "team"):
        segment = ""
    elif segment not in SEGMENTS:
        segment = ""
    reply_mode = "ai" if data.get("reply_mode") == "ai" else "template"
    ai_prompt = _clean(data.get("ai_prompt"), 1000)
    template = _clean(data.get("reply_template"), 2000)
    if not name:
        return jsonify({"code": 400, "msg": "规则名称不能为空"}), 400
    if reply_mode == "template" and not template:
        return jsonify({"code": 400, "msg": "固定模板回复需要填写回复内容"}), 400
    match_type = "all" if data.get("match_type") == "all" else "any"
    try:
        priority = max(0, min(int(data.get("priority") or 10), 9999))
        cooldown = max(0, min(int(data.get("cooldown_minutes") or 0), 1440))
    except (TypeError, ValueError):
        return jsonify({"code": 400, "msg": "优先级或冷却时间格式不正确"}), 400
    values = (
        name, 1 if data.get("enabled", True) else 0, _clean(data.get("platform"), 40),
        segment, _clean(data.get("keywords"), 1000), match_type, priority,
        reply_mode, ai_prompt, template,
        cooldown, 1 if data.get("once_per_contact") else 0, _now(),
    )
    with get_conn() as c:
        if rule_id:
            exists = c.execute("SELECT id FROM dm_rules WHERE id=?", (rule_id,)).fetchone()
            if not exists:
                return jsonify({"code": 404, "msg": "rule not found"}), 404
            c.execute("""UPDATE dm_rules SET name=?,enabled=?,platform=?,segment=?,keywords=?,
                match_type=?,priority=?,reply_mode=?,ai_prompt=?,reply_template=?,cooldown_minutes=?,once_per_contact=?,
                updated_at=? WHERE id=?""", values + (rule_id,))
            saved_id = rule_id
        else:
            cur = c.execute("""INSERT INTO dm_rules
                (name,enabled,platform,segment,keywords,match_type,priority,reply_mode,
                 ai_prompt,reply_template,cooldown_minutes,once_per_contact,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""", values)
            saved_id = cur.lastrowid
    return jsonify({"code": 200, "data": {"id": saved_id}, "msg": "ok"})


def delete_rule(rule_id: int):
    with get_conn() as c:
        c.execute("DELETE FROM dm_rules WHERE id=?", (rule_id,))
    return jsonify({"code": 200, "msg": "ok"})


def get_settings_api():
    with get_conn() as c:
        settings = _get_settings(c)
    return jsonify({"code": 200, "data": _public_settings(settings), "msg": None})


def update_settings():
    data = request.get_json(silent=True) or {}
    allowed = set(DEFAULT_SETTINGS.keys())
    with get_conn() as c:
        current = _get_settings(c)
        updated = dict(current)
        for key in allowed:
            if key in data:
                updated[key] = data[key]
        for key in ("enabled", "reply_comments", "ai_fallback"):
            updated[key] = 1 if updated.get(key) in (True, 1, "1", "true", "on") else 0
        try:
            updated["cooldown_minutes"] = max(0, min(int(updated.get("cooldown_minutes") or 0), 1440))
            updated["max_per_day"] = max(0, min(int(updated.get("max_per_day") or 0), 100))
            updated["ai_max_per_day"] = max(0, min(int(updated.get("ai_max_per_day") or 0), 500))
        except (TypeError, ValueError):
            return jsonify({"code": 400, "msg": "冷却时间、每日上限或 AI 每日上限格式不正确"}), 400
        for key in ("working_start", "working_end"):
            try:
                datetime.strptime(str(updated.get(key)), "%H:%M")
            except ValueError:
                return jsonify({"code": 400, "msg": "工作时间格式应为 HH:MM"}), 400
        updated["outbound_webhook"] = _clean(updated.get("outbound_webhook"), 1000)
        if updated["outbound_webhook"] and not (
                updated["outbound_webhook"].startswith("http://") or
                updated["outbound_webhook"].startswith("https://")):
            return jsonify({"code": 400, "msg": "发送连接器需使用 http:// 或 https://"}), 400
        updated["inbound_secret"] = _clean(updated.get("inbound_secret"), 200)
        updated["stop_keywords"] = _clean(updated.get("stop_keywords"), 500)
        c.execute("""UPDATE dm_settings SET enabled=?,working_start=?,working_end=?,weekdays=?,
            cooldown_minutes=?,max_per_day=?,reply_comments=?,ai_fallback=?,ai_max_per_day=?,
            outbound_webhook=?,inbound_secret=?,stop_keywords=?,updated_at=? WHERE id=1""",
            (updated["enabled"], updated["working_start"], updated["working_end"], updated["weekdays"],
             updated["cooldown_minutes"], updated["max_per_day"], updated["reply_comments"],
             updated["ai_fallback"], updated["ai_max_per_day"], updated["outbound_webhook"],
             updated["inbound_secret"], updated["stop_keywords"], _now()))
    return jsonify({"code": 200, "data": _public_settings(updated), "msg": "ok"})


def update_contact(cid: int):
    data = request.get_json(silent=True) or {}
    allowed = {
        "nickname", "segment", "stage", "source_content", "contact_info", "traveler_count",
        "origin", "travel_date", "company_name", "budget", "notes", "tags",
        "auto_reply_enabled", "owner_user_id", "owner_name", "next_follow_up_at",
        "follow_up_status", "last_follow_up_at",
    }
    with get_conn() as c:
        row = c.execute("SELECT * FROM dm_contacts WHERE id=?", (cid,)).fetchone()
        if not row:
            return jsonify({"code": 404, "msg": "contact not found"}), 404
        denied = _guard_contact(dict(row))
        if denied is not None:
            return denied
        merged = dict(row)
        for key in allowed:
            if key in data:
                merged[key] = data[key]
        if merged.get("segment") not in SEGMENTS:
            merged["segment"] = "unknown"
        if merged.get("stage") not in STAGES:
            merged["stage"] = "new"
        try:
            travelers = max(0, min(int(merged.get("traveler_count") or 0), 999))
        except (TypeError, ValueError):
            travelers = 0
        c.execute("""UPDATE dm_contacts SET nickname=?,segment=?,stage=?,source_content=?,
            contact_info=?,traveler_count=?,origin=?,travel_date=?,company_name=?,budget=?,
            notes=?,tags=?,
            auto_reply_enabled=?,owner_user_id=?,owner_name=?,next_follow_up_at=?,
            follow_up_status=?,updated_at=? WHERE id=?""",
            (_clean(merged.get("nickname"), 80), merged["segment"], merged["stage"],
             _clean(merged.get("source_content"), 500), _clean(merged.get("contact_info"), 120),
             travelers, _clean(merged.get("origin"), 80), _clean(merged.get("travel_date"), 80),
             _clean(merged.get("company_name"), 80), _clean(merged.get("budget"), 80),
             _clean(merged.get("notes"), 2000), _clean(merged.get("tags"), 500),
             1 if merged.get("auto_reply_enabled") in (True, 1, "1", "true") else 0,
             int(merged.get("owner_user_id") or 0), _clean(merged.get("owner_name"), 80),
             str(merged.get("next_follow_up_at") or "") or None,
             str(merged.get("follow_up_status") or "none"), _now(), cid))
        _record_stage_change(
            c, cid, str(row["stage"] or ""), str(merged["stage"] or ""),
            _clean(data.get("stage_note"), 500), access_scope.current_actor("system"),
        )
    return jsonify({"code": 200, "msg": "ok"})


def _raise_contact_denied(denied) -> None:
    if denied is not None:
        raise PermissionError("无权访问该会话")


def _prepare_manual_reply(
    cid: int, text: str, client_message_id: str = "", *, guard: bool = True,
) -> int:
    text = _clean(text, 2000)
    if not text:
        raise ValueError("回复内容不能为空")
    client_message_id = _clean(client_message_id, 160) or uuid.uuid4().hex
    with get_conn() as c:
        row = c.execute("SELECT * FROM dm_contacts WHERE id=?", (cid,)).fetchone()
        if not row:
            raise LookupError("conversation not found")
        contact = dict(row)
        if guard:
            _raise_contact_denied(_guard_contact(contact))
        existing = c.execute(
            "SELECT id,contact_id,content FROM messages WHERE client_message_id=?",
            (client_message_id,),
        ).fetchone()
        if existing:
            if int(existing["contact_id"] or 0) != int(cid):
                raise ValueError("幂等发送标识已用于其他会话")
            if str(existing["content"] or "") != text:
                raise ValueError("同一幂等发送标识不能用于不同内容")
            return int(existing["id"])
        try:
            out_id = _insert_outbound(
                c, contact, text, "replied", None, auto=False,
                client_message_id=client_message_id,
            )
        except sqlite3.IntegrityError:
            existing = c.execute(
                "SELECT id FROM messages WHERE client_message_id=?",
                (client_message_id,),
            ).fetchone()
            if not existing:
                raise
            return int(existing["id"])
        _log_reply(c, cid, None, out_id, None, "pending", "等待发送", text)
        c.execute("""UPDATE messages SET status='replied',handled_at=? WHERE contact_id=?
            AND direction='inbound' AND status='new'""", (_now(), cid))
        if contact.get("stage") in ("new", "engaged", "qualified"):
            c.execute("UPDATE dm_contacts SET stage='contacted',updated_at=? WHERE id=?", (_now(), cid))
            _record_stage_change(
                c, cid, str(contact.get("stage") or ""), "contacted",
                "已发送跟进回复", access_scope.current_actor("system"),
            )
    return int(out_id)


def _deliver_prepared_outbound(out_id: int) -> dict:
    with get_conn() as c:
        message = c.execute(
            "SELECT * FROM messages WHERE id=? AND direction='outbound'", (out_id,),
        ).fetchone()
        if not message:
            raise LookupError("待发送消息不存在")
        message = dict(message)
        if message.get("delivery_status") == "sent":
            return {
                "outbound_message_id": out_id,
                "client_message_id": message.get("client_message_id") or "",
                "delivery_status": "sent",
                "delivery_error": "",
                "already_sent": True,
            }
        contact_row = c.execute(
            "SELECT * FROM dm_contacts WHERE id=?", (message.get("contact_id"),),
        ).fetchone()
        if not contact_row:
            raise LookupError("conversation not found")
        contact = dict(contact_row)
        settings = _get_settings(c)
    delivery = _deliver_outbound(out_id, {
        "event": "dm.reply", "source": "flowops-manual", "platform": contact["platform"],
        "account": contact["account"], "external_user_id": contact["external_user_id"],
        "nickname": contact["nickname"], "conversation_id": contact["id"],
        "message_id": out_id, "text": message["content"],
        "client_message_id": message.get("client_message_id") or "",
        "raw_conversation_id": contact.get("external_conversation_id") or "",
        "conversation_type": int(contact.get("conversation_type") or 0),
        "conversation_short_id": contact.get("conversation_short_id") or "",
        "peer_user_id": contact.get("peer_user_id") or "",
    }, settings)
    return {
        "outbound_message_id": out_id,
        "client_message_id": message.get("client_message_id") or "",
        **delivery,
    }


def mark_outbound_failed(out_id: int, reason: str) -> bool:
    """把仍在 pending 的出站消息标成 failed。

    私信发送走异步任务；任务失败/被回收时如果不回写 messages，
    前端就会永远显示「发送中」（deliveryText('pending') === '发送中'）。
    """
    out_id = int(out_id or 0)
    if out_id <= 0:
        return False
    reason = _clean(reason, 300) or "发送失败"
    with get_conn() as c:
        row = c.execute(
            "SELECT delivery_status FROM messages WHERE id=? AND direction='outbound'",
            (out_id,),
        ).fetchone()
        if not row or str(row["delivery_status"] or "") in ("sent", "failed"):
            return False
        c.execute("UPDATE messages SET delivery_status='failed' WHERE id=?", (out_id,))
        c.execute(
            "UPDATE dm_reply_logs SET status='failed',reason=? WHERE outbound_message_id=?",
            (reason, out_id),
        )
    return True


def mark_outbound_uncertain(out_id: int, reason: str) -> bool:
    """发送结果未知（超时/异常可能已发出）：标为 uncertain，既不判失败也不自动重发。"""
    out_id = int(out_id or 0)
    if out_id <= 0:
        return False
    reason = _clean(reason, 300) or '发送结果未知，请人工到平台核对是否已收到'
    with get_conn() as c:
        row = c.execute(
            "SELECT delivery_status FROM messages WHERE id=? AND direction='outbound'", (out_id,),
        ).fetchone()
        if not row or str(row['delivery_status'] or '') in ('sent', 'failed'):
            return False
        c.execute("UPDATE messages SET delivery_status='uncertain', delivery_error=? WHERE id=?", (reason, out_id))
        try:
            c.execute(
                "UPDATE dm_reply_logs SET status='uncertain',reason=? WHERE outbound_message_id=?",
                (reason, out_id),
            )
        except Exception:
            pass
    return True


def _active_outbound_ids() -> set[int]:
    """还在排队/执行中的私信任务对应的 outbound 消息 id。"""
    try:
        import task_jobs

        conn = task_jobs.get_conn()
    except Exception:
        return set()
    ids: set[int] = set()
    try:
        rows = conn.execute(
            "SELECT params_json FROM async_task_jobs WHERE kind IN ('dm.reply','dm.media') "
            "AND status IN ('pending','running','uncertain')"
        ).fetchall()
        for row in rows:
            try:
                params = json.loads(row["params_json"] or "{}")
            except (TypeError, ValueError):
                continue
            value = int(params.get("outboundMessageId") or 0)
            if value > 0:
                ids.add(value)
    except Exception:
        return set()
    return ids


def reconcile_stuck_outbound(max_age_seconds: int = 180) -> int:
    """兜底：把既没有任务在跑、又长时间停在 pending 的出站消息标失败。

    典型成因是「消息已落库、任务没提交成功」（进程重启、队列库锁、
    提交异常），这类消息没有任何东西会再去更新它。
    """
    active = _active_outbound_ids()
    cutoff = f"-{max(30, int(max_age_seconds))} seconds"
    with get_conn() as c:
        # messages.created_at 由 _now() 写入，是**本地时间**；SQLite 的
        # datetime('now') 是 UTC。这里必须用 localtime，否则差 8 小时永远不命中。
        rows = c.execute(
            "SELECT id FROM messages WHERE direction='outbound' AND delivery_status='pending' "
            "AND created_at < datetime('now','localtime', ?)",
            (cutoff,),
        ).fetchall()
        stuck = [int(r["id"]) for r in rows if int(r["id"]) not in active]
    fixed = 0
    for out_id in stuck:
        if mark_outbound_failed(out_id, "发送任务未完成（无对应任务），已自动标记失败，可重发"):
            fixed += 1
    return fixed


def _manual_reply_payload(
    cid: int, text: str, *, guard: bool = True, client_message_id: str = "",
) -> dict:
    out_id = _prepare_manual_reply(
        cid, text, client_message_id=client_message_id, guard=guard,
    )
    return _deliver_prepared_outbound(out_id)


def manual_reply(cid: int):
    data = request.get_json(silent=True) or {}
    try:
        result = _manual_reply_payload(
            cid, str(data.get("text") or ""), guard=True,
            client_message_id=str(data.get("clientMessageId") or ""),
        )
    except ValueError as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    except LookupError:
        return jsonify({"code": 404, "msg": "conversation not found"}), 404
    except PermissionError as exc:
        return jsonify({"code": 403, "msg": str(exc)}), 403
    return jsonify({"code": 200, "data": result, "msg": "ok"})


def _manual_reply_media_payload(cid: int, filename: str, *, guard: bool = True) -> dict:
    """媒体回复核心流程：校验 → 拷贝 → 入库 → 投递。

    成功返回结果字典；失败用异常表达，同步路由据此映射成 HTTP 状态码，
    异步任务则把异常信息写进任务 error。与文本回复 ``_manual_reply_payload``
    保持同一套异常契约（ValueError/LookupError/PermissionError/OSError）。
    """
    filename = str(filename or "").strip()
    if not filename or filename != Path(filename).name:
        raise ValueError("媒体文件名不合法")
    source = (Path(BASE_DIR) / "videoFile" / filename).resolve()
    video_root = (Path(BASE_DIR) / "videoFile").resolve()
    if not source.is_file() or not source.is_relative_to(video_root):
        raise LookupError("媒体文件不存在，请重新上传")
    suffix = source.suffix.lower()
    if suffix in IMAGE_REPLY_SUFFIXES:
        media_type, content = "image", "[图片]"
    elif suffix in VIDEO_REPLY_SUFFIXES:
        media_type, content = "video", "[视频]"
    else:
        media_type, content = "file", "[文件]"
    with get_conn() as c:
        row = c.execute("SELECT * FROM dm_contacts WHERE id=?", (cid,)).fetchone()
        if not row:
            raise LookupError("conversation not found")
        contact = dict(row)
        if guard:
            _raise_contact_denied(_guard_contact(contact))
    platform = contact.get("platform")
    if platform == "抖音":
        raise ValueError("抖音创作者网页版暂不支持私信图片或附件发送，请改用文字发送")
    if platform not in ("视频号", "小红书"):
        raise ValueError(f"{platform or '当前平台'}暂不支持私信媒体发送")
    if platform == "小红书" and media_type not in ("image", "video"):
        raise ValueError("小红书私信仅支持图片或视频")
    if platform == "小红书":
        platform_limit = (
            MAX_XHS_VIDEO_REPLY_BYTES if media_type == "video" else MAX_XHS_IMAGE_REPLY_BYTES
        )
        limit_label = "100MB" if media_type == "video" else "10MB"
    else:
        platform_limit = MAX_CHANNELS_MEDIA_REPLY_BYTES
        limit_label = "25MB"
    if source.stat().st_size > min(platform_limit, MAX_MEDIA_REPLY_BYTES):
        raise ValueError(f"{platform}私信附件不能超过 {limit_label}")
    outbound_dir = Path(BASE_DIR) / "dm_media" / "outbound"
    outbound_dir.mkdir(parents=True, exist_ok=True)
    target = outbound_dir / f"{cid}-{uuid.uuid4().hex}{suffix}"
    try:
        shutil.copy2(source, target)
    except OSError as exc:
        raise OSError(f"媒体缓存失败：{str(exc)[:200]}") from exc
    with get_conn() as c:
        settings = _get_settings(c)
        media_path = target.relative_to(Path(BASE_DIR) / "dm_media").as_posix()
        out_id = _insert_outbound_media(c, contact, media_type, media_path, content)
        c.execute("""UPDATE messages SET status='replied',handled_at=?
            WHERE contact_id=? AND direction='inbound' AND status='new'""", (_now(), cid))
        if contact.get("stage") in ("new", "engaged", "qualified"):
            c.execute("UPDATE dm_contacts SET stage='contacted',updated_at=? WHERE id=?",
                      (_now(), cid))
    delivery = _deliver_outbound(out_id, {
        "event": "dm.media", "source": "flowops-manual", "platform": contact["platform"],
        "account": contact["account"], "external_user_id": contact["external_user_id"],
        "nickname": contact["nickname"], "conversation_id": cid,
        "message_id": out_id, "content": content, "media_file": str(source),
    }, settings)
    return {"outbound_message_id": out_id, "media_path": media_path, **delivery}


@bp.route("/dm/conversations/<int:cid>/reply-media", methods=["POST"])
def manual_reply_media(cid: int):
    data = request.get_json(silent=True) or {}
    try:
        result = _manual_reply_media_payload(cid, str(data.get("file") or ""), guard=True)
    except ValueError as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    except LookupError as exc:
        return jsonify({"code": 404, "msg": str(exc)}), 404
    except PermissionError as exc:
        return jsonify({"code": 403, "msg": str(exc)}), 403
    except OSError as exc:
        return jsonify({"code": 500, "msg": str(exc)}), 500
    return jsonify({"code": 200, "data": result, "msg": "ok"})


@bp.route("/dm/conversations/<int:cid>/reply-media-async", methods=["POST"])
def dm_reply_media_async(cid: int):
    body = request.get_json(silent=True) or {}
    filename = Path(str(body.get("file") or "")).name
    if not filename or filename != str(body.get("file") or ""):
        return jsonify({"code": 400, "msg": "媒体文件名不合法"}), 400
    with get_conn() as c:
        row = c.execute("SELECT * FROM dm_contacts WHERE id=?", (cid,)).fetchone()
    if not row:
        return jsonify({"code": 404, "msg": "conversation not found"}), 404
    denied = _guard_contact(dict(row))
    if denied is not None:
        return denied
    try:
        task = task_jobs.submit("dm.media", {"contactId": int(cid), "file": filename})
    except Exception as exc:
        return jsonify({
            "code": 503,
            "msg": "媒体发送任务提交失败，请稍后重试",
            "detail": str(exc)[:200],
        }), 503
    return jsonify({"code": 202, "msg": "私信媒体发送已开始", "data": task}), 202


def _ai_draft_payload(cid: int, *, guard: bool = True) -> dict:
    with get_conn() as c:
        row = c.execute("SELECT * FROM dm_contacts WHERE id=?", (cid,)).fetchone()
        if not row:
            raise LookupError("conversation not found")
        if guard:
            _raise_contact_denied(_guard_contact(dict(row)))
        contact = dict(row)
        last = c.execute("""SELECT content FROM messages m
            WHERE contact_id=? AND direction='inbound' AND """
            + _visible_message_sql("m") + """
            ORDER BY id DESC LIMIT 1""", (cid,)).fetchone()
        if not last:
            raise ValueError("该会话还没有客户来信")
        text = _build_ai_reply(c, contact, last["content"], contact["platform"])
    return {"reply": text}


def ai_draft(cid: int):
    try:
        result = _ai_draft_payload(cid, guard=True)
    except ValueError as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    except LookupError:
        return jsonify({"code": 404, "msg": "conversation not found"}), 404
    except PermissionError as exc:
        return jsonify({"code": 403, "msg": str(exc)}), 403
    except Exception as exc:
        return jsonify({"code": 500, "msg": str(exc)[:300]}), 500
    return jsonify({"code": 200, "data": result, "msg": None})


def analytics():
    today = datetime.now().strftime("%Y-%m-%d")
    # 今日区间用范围比较而不是 substr(created_at,1,10)=?：
    # created_at 统一是 'YYYY-MM-DD HH:MM:SS'，字典序即时间序，
    # 范围条件能走上索引，substr() 则会导致全表扫描。
    today_start = f"{today} 00:00:00"
    today_end = f"{today} 23:59:59"
    contact_scope, contact_args = account_scope_sql("c.platform", "c.account")
    message_scope, message_args = account_scope_sql("m.platform", "m.account")
    with get_conn() as c:
        def one(sql, args=()):
            return c.execute(sql, args).fetchone()[0]
        data = {
            "contacts": one("""SELECT COUNT(*) FROM dm_contacts c
                WHERE COALESCE(c.account_deleted,0)=0""" + contact_scope, contact_args),
            "pending": one("""SELECT COUNT(*) FROM dm_contacts c WHERE COALESCE(c.account_deleted,0)=0
                AND EXISTS
                (SELECT 1 FROM messages m WHERE m.contact_id=c.id AND m.direction='inbound'
                    AND m.status='new' AND """ + _visible_message_sql("m", "c") + """)""" + contact_scope, contact_args),
            "high_intent": one("""SELECT COUNT(*) FROM dm_contacts c
                WHERE c.intent='high' AND COALESCE(c.account_deleted,0)=0""" + contact_scope, contact_args),
            "interested": one("""SELECT COUNT(*) FROM dm_contacts c
                WHERE c.segment='interested' AND COALESCE(c.account_deleted,0)=0""" + contact_scope, contact_args),
            "qualified": one("""SELECT COUNT(*) FROM dm_contacts c WHERE COALESCE(c.account_deleted,0)=0
                AND (c.stage IN ('qualified','contacted','converted')
                    OR (c.intent='high' AND (c.contact_info!='' OR c.traveler_count>0 OR c.origin!=''
                        OR c.travel_date!='' OR c.company_name!='' OR c.budget!='')))""" + contact_scope,
                contact_args),
            "today_inbound": one("""SELECT COUNT(*) FROM messages m WHERE m.direction='inbound'
                AND m.sent_at>=? AND m.sent_at<=? AND """
                + _visible_message_sql("m") + message_scope,
                (today_start, today_end, *message_args)),
            "today_auto": one("""SELECT COUNT(*) FROM dm_reply_logs l
                JOIN dm_contacts c ON c.id=l.contact_id
                WHERE l.created_at>=? AND l.created_at<=? AND l.status IN ('sent','ready')
                AND COALESCE(c.account_deleted,0)=0""" + contact_scope,
                (today_start, today_end, *contact_args)),
            "sent": one("""SELECT COUNT(*) FROM dm_reply_logs l
                JOIN dm_contacts c ON c.id=l.contact_id
                WHERE l.status='sent' AND COALESCE(c.account_deleted,0)=0""" + contact_scope,
                contact_args),
            "ready": one("""SELECT COUNT(*) FROM dm_reply_logs l
                JOIN dm_contacts c ON c.id=l.contact_id
                WHERE l.status='ready' AND COALESCE(c.account_deleted,0)=0""" + contact_scope,
                contact_args),
            "failed": one("""SELECT COUNT(*) FROM dm_reply_logs l
                JOIN dm_contacts c ON c.id=l.contact_id
                WHERE l.status='failed' AND COALESCE(c.account_deleted,0)=0""" + contact_scope,
                contact_args),
            "skipped": one("""SELECT COUNT(*) FROM dm_reply_logs l
                JOIN dm_contacts c ON c.id=l.contact_id
                WHERE l.status='skipped' AND COALESCE(c.account_deleted,0)=0""" + contact_scope,
                contact_args),
        }
        data["top_rules"] = [dict(r) for r in c.execute("""SELECT r.name, COUNT(*) count
            FROM dm_reply_logs l JOIN dm_rules r ON r.id=l.rule_id
            JOIN dm_contacts c ON c.id=l.contact_id
            WHERE l.status IN ('sent','ready') AND COALESCE(c.account_deleted,0)=0""" + contact_scope + """
            GROUP BY l.rule_id ORDER BY count DESC LIMIT 5""", contact_args).fetchall()]
        data["stage_counts"] = [dict(r) for r in c.execute(
            """SELECT c.stage, COUNT(*) count FROM dm_contacts c
            WHERE COALESCE(c.account_deleted,0)=0""" + contact_scope +
            " GROUP BY c.stage", contact_args).fetchall()]
        data["segment_counts"] = [dict(r) for r in c.execute(
            """SELECT c.segment, COUNT(*) count FROM dm_contacts c
            WHERE COALESCE(c.account_deleted,0)=0""" + contact_scope +
            " GROUP BY c.segment", contact_args).fetchall()]
    return jsonify({"code": 200, "data": data, "msg": None})


def export_contacts():
    segment = request.args.get("segment")
    scope_sql, args = account_scope_sql()
    sql = "SELECT * FROM dm_contacts WHERE COALESCE(account_deleted,0)=0" + scope_sql
    if segment:
        sql += " AND segment=?"
        args.append(segment)
    sql += " ORDER BY COALESCE(last_sort_at,last_message_at) DESC"
    with get_conn() as c:
        rows = [dict(r) for r in c.execute(sql, args).fetchall()]
    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow(["昵称", "平台", "账号", "客群", "意向", "阶段", "联系方式", "公司/单位",
                     "出发地", "出行人数", "预算范围", "出行日期", "来源内容", "备注", "标签",
                     "最后联系时间"])
    for row in rows:
        writer.writerow([
            row.get("nickname", ""), row.get("platform", ""), row.get("account", ""),
            SEGMENTS.get(row.get("segment"), "未分类"), row.get("intent", ""),
            STAGES.get(row.get("stage"), row.get("stage", "")), row.get("contact_info", ""),
            row.get("company_name", ""), row.get("origin", ""), row.get("traveler_count", 0),
            row.get("budget", ""), row.get("travel_date", ""), row.get("source_content", ""),
            row.get("notes", ""), row.get("tags", ""), row.get("last_message_at", ""),
        ])
    return Response(output.getvalue(), mimetype="text/csv; charset=utf-8", headers={
        "Content-Disposition": "attachment; filename=yunce-leads.csv",
    })


_INBOUND_RATE_LOCK = threading.Lock()
_INBOUND_RATE: dict[str, list[float]] = {}


def _inbound_rate_ok() -> bool:
    key = str(request.remote_addr or "unknown")
    now = time.monotonic()
    cutoff = now - INBOUND_RATE_WINDOW
    with _INBOUND_RATE_LOCK:
        stamps = [value for value in _INBOUND_RATE.get(key, []) if value >= cutoff]
        if len(stamps) >= INBOUND_RATE_LIMIT:
            _INBOUND_RATE[key] = stamps
            return False
        stamps.append(now)
        _INBOUND_RATE[key] = stamps
    return True


def _check_inbound_secret(settings: dict, body: dict, raw_body: bytes = b""):
    expected = _clean(settings.get("inbound_secret"), 200)
    signature = str(request.headers.get("X-YunCe-Signature") or "").strip()
    if signature:
        if not expected:
            return False
        timestamp = str(request.headers.get("X-YunCe-Timestamp") or "").strip()
        try:
            created_at = int(timestamp)
        except (TypeError, ValueError):
            return False
        if abs(int(time.time()) - created_at) > HUB_SIGNATURE_WINDOW:
            return False
        supplied = signature.removeprefix("sha256=").lower()
        message = timestamp.encode("ascii") + b"." + (raw_body or b"")
        digest = hmac.new(expected.encode("utf-8"), message, hashlib.sha256).hexdigest()
        return hmac.compare_digest(supplied, digest)
    supplied = (request.headers.get("X-YunCe-Secret")
                or request.headers.get("X-FlowOps-Secret")
                or body.get("secret"))
    if expected:
        return hmac.compare_digest(str(supplied or ""), expected)
    # 本机单用户模式允许零配置接入；一旦启用后台 Token，就拒绝无密钥 Webhook。
    return not (runtime_config.ACCESS_TOKEN or runtime_config.TOKENS_FILE)


@bp.route("/dm/conversations", methods=["GET"])
def dm_conversations():
    return list_conversations()


@bp.route("/dm/priority-leads", methods=["GET"])
def dm_priority_leads():
    try:
        limit = int(request.args.get("limit") or 8)
    except (TypeError, ValueError):
        limit = 8
    return jsonify({"code": 200, "data": priority_leads(limit), "msg": None})


@bp.route("/dm/conversations/<int:cid>", methods=["GET"])
def dm_conversation(cid):
    return conversation_detail(cid)


@bp.route("/dm/conversations/<int:cid>/read", methods=["POST"])
def dm_conversation_read(cid):
    return mark_conversation_read(cid)


@bp.route("/dm/conversations/<int:cid>/delivery-alternatives", methods=["GET"])
def dm_delivery_alternatives(cid):
    """8610 之后能干什么：把"发不出去"翻译成可执行的替代动作。

    平台限制是会话级的，接口投递被拒不代表这个客户联系不上——只是这条路
    走不通。这里按可用信息给出替代方案，前端据此渲染"改用其它方式"面板。
    """
    with get_conn() as c:
        row = c.execute(
            """SELECT id, platform, account, external_user_id, nickname,
                      contact_info, last_inbound_at, message_count,
                      pending_delivery, company_name, tags
                 FROM dm_contacts WHERE id=?""",
            (cid,),
        ).fetchone()
        if not row:
            return jsonify({"code": 404, "msg": "conversation not found"}), 404
        stats = c.execute(
            # 只统计"真的尝试发送"：history 是从平台历史里导进来的我方消息，
            # 算进去会把"发了 16 次"这种假数字摆给操作员看。
            """SELECT SUM(CASE WHEN COALESCE(auto_reply_status,'')<>'history'
                               THEN 1 ELSE 0 END) AS attempts,
                      SUM(CASE WHEN delivery_status='failed'
                                AND COALESCE(auto_reply_status,'')<>'history'
                               THEN 1 ELSE 0 END) AS failed
                 FROM messages WHERE contact_id=? AND direction='outbound'""",
            (cid,),
        ).fetchone()
    item = dict(row)
    platform = str(item.get("platform") or "")
    account = str(item.get("account") or "")
    external_user_id = str(item.get("external_user_id") or "")
    block = None
    try:
        import dm_delivery_guard

        block = dm_delivery_guard.blocked(platform, account, external_user_id)
    except Exception:
        block = None

    contact_info = _clean(item.get("contact_info"), 200)
    last_inbound = str(item.get("last_inbound_at") or "")
    failed = int((stats["failed"] if stats else 0) or 0)
    attempts = int((stats["attempts"] if stats else 0) or 0)

    options = [{
        "key": "copy",
        "label": "复制话术，到抖音 App 里手动发送",
        "detail": "平台限制的是接口投递；人工在 App 内发送通常仍然可用。",
    }, {
        "key": "wait_inbound",
        "label": "等对方先发一条，再回复",
        "detail": (
            f"对方最后一条消息：{last_inbound}"
            if last_inbound else
            "对方还没发过消息——陌生首触是 8610 最高发的场景。"
        ),
    }, {
        "key": "comment",
        "label": "去对方最新作品下留言",
        "detail": "评论区不受私信权限限制；注意别在评论里留联系方式。",
    }]
    if contact_info:
        options.append({
            "key": "phone",
            "label": "改用电话 / 微信联系",
            "detail": contact_info,
        })

    return jsonify({
        "code": 200,
        "data": {
            "blocked": bool(block),
            "blockedUntil": (block or {}).get("blocked_until") or "",
            "remainingSeconds": int((block or {}).get("remainingSeconds") or 0),
            "reason": (block or {}).get("reason") or "",
            "attempts": attempts,
            "failed": failed,
            "contactInfo": contact_info,
            "nickname": item.get("nickname") or "",
            "options": options,
        },
        "msg": None,
    }), 200


@bp.route("/dm/conversations/<int:cid>/reply", methods=["POST"])
def dm_reply(cid):
    return manual_reply(cid)


@bp.route("/dm/conversations/<int:cid>/delivery-unblock", methods=["POST"])
def dm_delivery_unblock(cid):
    """人工解除 8610 冷静期。

    平台限制是会话级的，冷静期只是防秒连击的自我保护。操作员确认"对方已经
    回关/已回复"之后，必须能立刻重试，不能被 24 小时锁死。
    """
    with get_conn() as c:
        row = c.execute(
            "SELECT platform, account, external_user_id, nickname FROM dm_contacts WHERE id=?",
            (cid,),
        ).fetchone()
    if not row:
        return jsonify({"code": 404, "msg": "conversation not found"}), 404
    try:
        import dm_delivery_guard

        dm_delivery_guard.clear(
            str(row["platform"] or ""), str(row["account"] or ""),
            str(row["external_user_id"] or ""),
        )
    except Exception as exc:
        return jsonify({"code": 500, "msg": str(exc), "data": None}), 500
    return jsonify({
        "code": 200, "msg": "已解除投递冷静期，可以重试发送", "data": None,
    }), 200


@bp.route("/dm/conversations/<int:cid>/reply-async", methods=["POST"])
def dm_reply_async(cid):
    body = request.get_json(silent=True) or {}
    text = _clean(body.get("text"), 2000)
    if not text:
        return jsonify({"code": 400, "msg": "回复内容不能为空"}), 400
    try:
        out_id = _prepare_manual_reply(
            cid, text,
            client_message_id=str(body.get("clientMessageId") or ""),
            guard=True,
        )
    except ValueError as exc:
        return jsonify({"code": 400, "msg": str(exc)}), 400
    except LookupError:
        return jsonify({"code": 404, "msg": "conversation not found"}), 404
    except PermissionError as exc:
        return jsonify({"code": 403, "msg": str(exc)}), 403
    try:
        task = task_jobs.submit("dm.reply", {
            "contactId": int(cid), "text": text, "outboundMessageId": out_id,
        })
    except Exception as exc:
        # 消息已经落库成 pending；任务提交失败必须立刻回滚成 failed，
        # 否则这条消息没有任何东西会更新它，前端永远显示「发送中」。
        mark_outbound_failed(out_id, f"发送任务提交失败：{str(exc)[:200]}")
        return jsonify({
            "code": 503,
            "msg": "发送任务提交失败，请稍后重试",
            "detail": str(exc)[:200],
        }), 503
    return jsonify({"code": 202, "msg": "私信发送已开始", "data": task}), 202


@bp.route("/dm/conversations/<int:cid>/ai-draft", methods=["POST"])
def dm_ai_draft(cid):
    return ai_draft(cid)


@bp.route("/dm/conversations/<int:cid>/ai-draft-async", methods=["POST"])
def dm_ai_draft_async(cid):
    with get_conn() as c:
        row = c.execute("SELECT * FROM dm_contacts WHERE id=?", (cid,)).fetchone()
    if not row:
        return jsonify({"code": 404, "msg": "conversation not found"}), 404
    denied = _guard_contact(dict(row))
    if denied is not None:
        return denied
    task = task_jobs.submit("dm.ai_draft", {"contactId": int(cid)})
    return jsonify({"code": 202, "msg": "AI 草稿生成已开始", "data": task}), 202


@bp.route("/dm/contacts/<int:cid>", methods=["PUT"])
def dm_contact_update(cid):
    return update_contact(cid)


@bp.route("/dm/inbound", methods=["POST"])
def dm_inbound():
    content_length = int(request.content_length or 0)
    if content_length > MAX_INBOUND_BYTES:
        return jsonify({"code": 413, "msg": "Webhook 请求体过大"}), 413
    if not _inbound_rate_ok():
        return jsonify({"code": 429, "msg": "Webhook 请求过于频繁"}), 429
    raw_body = request.get_data(cache=True) or b""
    if len(raw_body) > MAX_INBOUND_BYTES:
        return jsonify({"code": 413, "msg": "Webhook 请求体过大"}), 413
    body = request.get_json(silent=True) or {}
    with get_conn() as c:
        settings = _get_settings(c)
    if not _check_inbound_secret(settings, body, raw_body):
        return jsonify({"code": 401, "msg": "unauthorized"}), 401
    items = body.get("items") if isinstance(body.get("items"), list) else None
    if items is not None and len(items) > MAX_INBOUND_ITEMS:
        return jsonify({
            "code": 413,
            "msg": f"单次最多接收 {MAX_INBOUND_ITEMS} 条私信",
        }), 413
    force_draft = _as_bool(body.get("draft_only"), False)
    if items is not None:
        result = ingest_many(
            items, allow_auto_reply=_as_bool(body.get("auto_reply"), True),
            force_draft=force_draft,
        )
        return jsonify({"code": 200, "data": result, "msg": "ok"})
    result = ingest_message(
        body, allow_auto_reply=_as_bool(body.get("auto_reply"), True),
        force_draft=force_draft,
    )
    if result.get("error"):
        return jsonify({"code": 400, "msg": result["error"]}), 400
    return jsonify({"code": 200, "data": result, "msg": "ok"})


@bp.route("/dm/import", methods=["POST"])
def dm_import():
    body = request.get_json(silent=True) or {}
    items = body.get("items") or []
    if not isinstance(items, list) or not items:
        return jsonify({"code": 400, "msg": "没有可导入的消息"}), 400
    result = ingest_many(
        items, allow_auto_reply=_as_bool(body.get("auto_reply"), False),
        force_draft=_as_bool(body.get("draft_only"), False),
    )
    return jsonify({"code": 200, "data": result, "msg": "ok"})


@bp.route("/dm/simulate", methods=["POST"])
def dm_simulate():
    return simulate_inbound()


@bp.route("/dm/rules", methods=["GET"])
def dm_rules_get():
    return list_rules()


@bp.route("/dm/rules", methods=["POST"])
def dm_rules_post():
    return save_rule()


@bp.route("/dm/rules/<int:rid>", methods=["PUT"])
def dm_rules_put(rid):
    return save_rule(rid)


@bp.route("/dm/rules/<int:rid>", methods=["DELETE"])
def dm_rules_delete(rid):
    return delete_rule(rid)


@bp.route("/dm/settings", methods=["GET"])
def dm_settings_get():
    return get_settings_api()


@bp.route("/dm/settings", methods=["PUT"])
def dm_settings_put():
    return update_settings()


@bp.route("/dm/analytics", methods=["GET"])
def dm_analytics():
    return analytics()


@bp.route("/dm/export", methods=["GET"])
def dm_export():
    return export_contacts()


@bp.route("/dm/storage/health", methods=["GET"])
def dm_storage_health():
    """聊天记录落盘自检：库文件/ WAL 体积、完整性、行数与备份列表。"""
    return jsonify({"code": 200, "data": storage_health(), "msg": None})


@bp.route("/dm/storage/checkpoint", methods=["POST"])
def dm_storage_checkpoint():
    data = request.get_json(silent=True) or {}
    result = checkpoint_storage(_clean(data.get("mode"), 20) or "TRUNCATE")
    return jsonify({
        "code": 200 if result.get("ok") else 409,
        "data": result,
        "msg": "已合并到主库文件" if result.get("ok") else "WAL 仍被其它连接占用，稍后再试",
    }), (200 if result.get("ok") else 409)


@bp.route("/dm/storage/backup", methods=["POST"])
def dm_storage_backup():
    data = request.get_json(silent=True) or {}
    try:
        keep = max(1, min(int(data.get("keep") or BACKUP_KEEP), 60))
    except (TypeError, ValueError):
        keep = BACKUP_KEEP
    path = backup_storage(keep=keep)
    if not path:
        return jsonify({"code": 500, "data": None, "msg": "备份失败：数据库文件不存在"}), 500
    return jsonify({"code": 200, "data": {"path": path}, "msg": "备份完成"})


init_db()
