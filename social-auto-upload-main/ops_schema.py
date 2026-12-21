# -*- coding: utf-8 -*-
"""运营中心数据库（ops_center.db）的唯一 DDL 来源。

为什么需要这个模块
------------------
`ops_center.db` 之前被两个模块各自建表：

* ``dm_ops.py``    —— 完整版 schema（messages / dm_contacts / dm_rules / ...）
* ``ops_center.py`` —— 一个**子集**版 schema（messages 只有一半字段）

两个模块用的是同一个数据库文件，但 ``CREATE TABLE IF NOT EXISTS`` 只在
表**不存在**时才生效。所以谁先跑谁说了算：如果 ``ops_center`` 先初始化，
``messages`` 表就少了 ``direction`` / ``external_user_id`` /
``auto_reply_status`` 三列，之后 ``dm_ops`` 的插入语句会直接报
``no such column``；反之则 ``ops_center`` 的旧版查询会少字段。

更隐蔽的是：两个模块的 ``init_db()`` 都在 import 时执行，导入顺序决定
库结构，**换一个导入顺序就是另一种结构**——典型的"能跑但随时会炸"。

现在把 DDL 收敛到这个模块，两边都调用同一份 ``ensure_schema()``，
结构只由一处定义，谁先 import 都得到一样的表。
"""
from __future__ import annotations

import sqlite3

# 迁移 scope：所有模块共用同一个 scope，保证只跑一次。
SCHEMA_SCOPE = "ops_center"

# ---- 基础表结构 -------------------------------------------------------
# 这里是 messages / message_templates 的**权威定义**。
# dm_ops 和 ops_center 都不要再自己写一份。
MESSAGES_DDL = """CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT DEFAULT '', account TEXT DEFAULT '',
    msg_type TEXT DEFAULT 'comment', author TEXT DEFAULT '',
    content TEXT NOT NULL, source_content TEXT DEFAULT '',
    media_type TEXT DEFAULT '', media_url TEXT DEFAULT '',
    media_thumb_url TEXT DEFAULT '', media_path TEXT DEFAULT '',
    media_thumb_path TEXT DEFAULT '',
    intent TEXT DEFAULT 'low', status TEXT DEFAULT 'new',
    reply_text TEXT DEFAULT '',
    -- created_at is when this row entered our database.
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    legacy_created_at DATETIME,
    -- sent_at is the platform/event time. It may be unknown for legacy rows.
    sent_at DATETIME,
    ingested_at DATETIME,
    time_source TEXT DEFAULT '',
    -- sort_at controls ordering only; sent_at remains the displayed platform time.
    sort_at DATETIME,
    sort_order INTEGER DEFAULT 0,
    order_source TEXT DEFAULT '',
    raw_conversation_id TEXT DEFAULT '',
    conversation_type INTEGER DEFAULT 0,
    conversation_short_id TEXT DEFAULT '',
    platform_sequence TEXT DEFAULT '',
    client_message_id TEXT DEFAULT '',
    provider_data TEXT DEFAULT '',
    handled_at DATETIME, contact_id INTEGER,
    external_user_id TEXT DEFAULT '', external_message_id TEXT DEFAULT '',
    direction TEXT DEFAULT 'inbound', delivery_status TEXT DEFAULT 'received',
    auto_reply_status TEXT DEFAULT '', matched_rule_id INTEGER)"""

MESSAGE_TEMPLATES_DDL = """CREATE TABLE IF NOT EXISTS message_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, content TEXT NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP)"""

# 评论运营专用表。
#
# 为什么不在 messages 表里凑合：评论操作（回复 / 点赞 / 删除 / 置顶）需要
# **平台侧的评论 ID 和所属作品 ID**，这两个字段在 messages 表里没有；而
# messages 表是私信与评论共用的，塞进去会让私信查询平白变宽。
#
# 这张表是评论的运营视图：一条评论一行，记录平台标识 + 操作状态
# （已点赞 / 已置顶 / 已回复），前端据此渲染按钮的开关态。
COMMENT_ITEMS_DDL = """CREATE TABLE IF NOT EXISTS comment_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL DEFAULT '',
    account TEXT NOT NULL DEFAULT '',
    account_id INTEGER,
    comment_id TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    source_title TEXT DEFAULT '',
    author TEXT DEFAULT '',
    content TEXT DEFAULT '',
    created_at TEXT DEFAULT '',
    like_count INTEGER DEFAULT 0,
    reply_count INTEGER DEFAULT 0,
    liked INTEGER DEFAULT 0,
    pinned INTEGER DEFAULT 0,
    replied_at TEXT DEFAULT '',
    reply_text TEXT DEFAULT '',
    deleted_at TEXT DEFAULT '',
    intent_level TEXT DEFAULT 'low',
    risk_level TEXT DEFAULT 'normal',
    processing_status TEXT DEFAULT 'pending',
    classification_reason TEXT DEFAULT '',
    converted_contact_id INTEGER DEFAULT 0,
    conversion_note TEXT DEFAULT '',
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(platform, account, comment_id))"""


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """返回表的列名集合。"""
    try:
        return {
            row["name"]
            for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
    except (sqlite3.DatabaseError, TypeError, IndexError, KeyError):
        return set()


def ensure_column(conn: sqlite3.Connection, table: str, name: str, ddl: str) -> bool:
    """缺列就补一列，返回是否发生了变更。"""
    if name in table_columns(conn, table):
        return False
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
    return True


def ensure_messages_columns(conn: sqlite3.Connection) -> list[str]:
    """把老库里的 messages 表补齐到当前定义。

    早期版本建出来的 messages 表少了几个字段。这里显式补列，
    这样即使数据库是老版本建的，也不会出现 "no such column"。
    返回补齐的列名列表。
    """
    added: list[str] = []
    for name, ddl in (
        ("contact_id", "INTEGER"),
        ("external_user_id", "TEXT DEFAULT ''"),
        ("external_message_id", "TEXT DEFAULT ''"),
        ("direction", "TEXT DEFAULT 'inbound'"),
        ("delivery_status", "TEXT DEFAULT 'received'"),
        ("auto_reply_status", "TEXT DEFAULT ''"),
        ("matched_rule_id", "INTEGER"),
        ("reply_text", "TEXT DEFAULT ''"),
        ("handled_at", "DATETIME"),
        ("source_content", "TEXT DEFAULT ''"),
        ("sent_at", "DATETIME"),
        ("ingested_at", "DATETIME"),
        ("legacy_created_at", "DATETIME"),
        ("time_source", "TEXT DEFAULT ''"),
        ("sort_at", "DATETIME"),
        ("sort_order", "INTEGER DEFAULT 0"),
        ("order_source", "TEXT DEFAULT ''"),
        ("raw_conversation_id", "TEXT DEFAULT ''"),
        ("conversation_type", "INTEGER DEFAULT 0"),
        ("conversation_short_id", "TEXT DEFAULT ''"),
        ("platform_sequence", "TEXT DEFAULT ''"),
        ("client_message_id", "TEXT DEFAULT ''"),
        ("provider_data", "TEXT DEFAULT ''"),
        ("media_type", "TEXT DEFAULT ''"),
        ("media_url", "TEXT DEFAULT ''"),
        ("media_thumb_url", "TEXT DEFAULT ''"),
        ("media_path", "TEXT DEFAULT ''"),
        ("media_thumb_path", "TEXT DEFAULT ''"),
    ):
        if ensure_column(conn, "messages", name, ddl):
            added.append(name)
    return added


def ensure_core_schema(conn: sqlite3.Connection) -> list[str]:
    """确保 messages / message_templates / comment_items 存在且字段齐全。

    这是 ``ops_center`` 和 ``dm_ops`` 都会调用的公共部分。
    返回本次补齐的列名列表。
    """
    conn.execute(MESSAGES_DDL)
    conn.execute(MESSAGE_TEMPLATES_DDL)
    conn.execute(COMMENT_ITEMS_DDL)
    # ``comment_items`` was originally created with only the platform/action
    # columns.  P0 collaboration later added triage fields in a separate
    # migration.  CREATE TABLE IF NOT EXISTS does not update existing tables,
    # and installs where p0_workspace.ensure_schema() had not run yet returned
    # HTTP 500 from the comment list.  Keep these additive migrations beside
    # the table definition so every caller gets the same schema.
    for name, ddl in (
        ("account_id", "INTEGER"),
        ("source_id", "TEXT DEFAULT ''"),
        ("source_title", "TEXT DEFAULT ''"),
        ("author", "TEXT DEFAULT ''"),
        ("content", "TEXT DEFAULT ''"),
        ("created_at", "TEXT DEFAULT ''"),
        ("like_count", "INTEGER DEFAULT 0"),
        ("reply_count", "INTEGER DEFAULT 0"),
        ("liked", "INTEGER DEFAULT 0"),
        ("pinned", "INTEGER DEFAULT 0"),
        ("replied_at", "TEXT DEFAULT ''"),
        ("reply_text", "TEXT DEFAULT ''"),
        ("deleted_at", "TEXT DEFAULT ''"),
        ("intent_level", "TEXT DEFAULT 'low'"),
        ("risk_level", "TEXT DEFAULT 'normal'"),
        ("processing_status", "TEXT DEFAULT 'pending'"),
        ("classification_reason", "TEXT DEFAULT ''"),
        ("converted_contact_id", "INTEGER DEFAULT 0"),
        ("conversion_note", "TEXT DEFAULT ''"),
    ):
        ensure_column(conn, "comment_items", name, ddl)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_comment_items_account "
        "ON comment_items(platform, account)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_comment_items_source "
        "ON comment_items(source_id)"
    )
    return ensure_messages_columns(conn)


def ensure_ops_center_indexes(conn: sqlite3.Connection) -> None:
    """运营中心自己用到的索引。"""
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_status ON messages(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_intent ON messages(intent)")
