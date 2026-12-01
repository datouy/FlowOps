# -*- coding: utf-8 -*-
"""Create deterministic sample conversations for the portable demo.

The seed is intentionally idempotent. It only adds rows whose demo identifiers
are missing, so a user can click through the workbench without resetting the
sample on every launch. Real platform accounts take precedence over this data
through ``runtime_config.DEMO_MODE`` in ``dm_ops.active_account_pairs``.
"""
from __future__ import annotations

import argparse
import os
from datetime import datetime, timedelta

os.environ.setdefault("YUNCE_DEMO_MODE", "1")

import dm_ops  # noqa: E402 - environment must be set before runtime_config loads
from dm_ops import DEMO_ACCOUNT_PAIRS  # noqa: E402


CONTACTS = [
    {
        "external_user_id": "demo-wang",
        "nickname": "王女士",
        "platform": "抖音",
        "account": DEMO_ACCOUNT_PAIRS[0][1],
        "segment": "interested",
        "intent": "high",
        "stage": "qualified",
        "source_content": "三亚亲子 5 日游｜酒店＋接机",
        "contact_info": "微信 demo_wang",
        "traveler_count": 3,
        "origin": "上海",
        "travel_date": "12月20日",
        "budget": "人均 5000",
        "tags": "亲子游,三亚,高意向",
        "notes": "客户想住海景房，孩子 6 岁。",
        "unread": 2,
        "minutes_ago": 8,
        "follow_up_minutes": -30,
        "follow_up_status": "pending",
        "messages": [
            ("outbound", "您好，三亚亲子线可以按 3 人单独安排，您计划什么时候出发？", "read"),
            ("inbound", "12月20日从上海出发，3个人，孩子6岁。想要海景房，人均预算5000左右。", "read"),
            ("inbound", "方便的话加微信 demo_wang，麻烦发我一份带酒店的行程和报价。", "new"),
            ("inbound", "另外问一下接机和儿童早餐包含吗？", "new"),
        ],
    },
    {
        "external_user_id": "demo-li",
        "nickname": "李先生",
        "platform": "小红书",
        "account": DEMO_ACCOUNT_PAIRS[1][1],
        "segment": "new",
        "intent": "high",
        "stage": "engaged",
        "source_content": "春节全家出游怎么选？",
        "contact_info": "",
        "traveler_count": 2,
        "origin": "杭州",
        "travel_date": "春节",
        "budget": "1.2万",
        "tags": "春节,情侣",
        "notes": "正在比较云南和广西。",
        "unread": 1,
        "minutes_ago": 42,
        "follow_up_minutes": 90,
        "follow_up_status": "pending",
        "messages": [
            ("inbound", "春节想和对象出去玩，从杭州出发，两个人预算1.2万，云南和广西哪个更推荐？", "new"),
            ("outbound", "两个方向都适合，您更看重自然风景还是休闲度假？我可以按春节档期分别做方案。", "sent"),
            ("inbound", "更想轻松一点，不要每天赶路，你有具体线路吗？", "new"),
        ],
    },
    {
        "external_user_id": "demo-chen",
        "nickname": "陈老师",
        "platform": "视频号",
        "account": DEMO_ACCOUNT_PAIRS[2][1],
        "segment": "interested",
        "intent": "high",
        "stage": "qualified",
        "source_content": "学校研学活动案例",
        "contact_info": "电话 000-0000-0000",
        "traveler_count": 36,
        "origin": "深圳",
        "travel_date": "1月15日",
        "budget": "人均 3000",
        "company_name": "示例教育机构",
        "tags": "研学,团队,重点客户",
        "notes": "需要发票、保险和随队老师方案。",
        "unread": 1,
        "minutes_ago": 130,
        "follow_up_minutes": 240,
        "follow_up_status": "pending",
        "messages": [
            ("inbound", "我们是示例教育机构，1月15日想组织36名学生研学，从深圳出发，人均预算3000。", "read"),
            ("inbound", "需要提供保险、发票和随队老师安排，能否发一份正式方案？", "new"),
        ],
    },
    {
        "external_user_id": "demo-zhou",
        "nickname": "周女士",
        "platform": "抖音",
        "account": DEMO_ACCOUNT_PAIRS[0][1],
        "segment": "new",
        "intent": "medium",
        "stage": "new",
        "source_content": "周末短途合集",
        "contact_info": "",
        "traveler_count": 5,
        "origin": "南京",
        "travel_date": "周末",
        "budget": "",
        "tags": "周边游",
        "notes": "两大三小，希望车程不超过 3 小时。",
        "unread": 1,
        "minutes_ago": 360,
        "follow_up_minutes": 1440,
        "follow_up_status": "pending",
        "messages": [
            ("inbound", "周末想带家人出去两天，两大三小，从南京出发，有不太远的地方吗？", "new"),
        ],
    },
    {
        "external_user_id": "demo-liu",
        "nickname": "刘先生",
        "platform": "小红书",
        "account": DEMO_ACCOUNT_PAIRS[1][1],
        "segment": "general",
        "intent": "medium",
        "stage": "engaged",
        "source_content": "公司团建目的地对比",
        "contact_info": "",
        "traveler_count": 18,
        "origin": "苏州",
        "travel_date": "下个月",
        "budget": "",
        "tags": "团建,待确认",
        "notes": "正在比较莫干山和安吉。",
        "unread": 0,
        "minutes_ago": 1200,
        "follow_up_minutes": 2880,
        "follow_up_status": "pending",
        "messages": [
            ("inbound", "公司下个月想做两天一夜团建，18人从苏州出发，莫干山和安吉哪个更合适？", "read"),
            ("outbound", "两个地方都可以，我先把车程、住宿档位和团建项目对比发您。", "sent"),
        ],
    },
]


def _dt(minutes_ago: int) -> str:
    return (datetime.now() - timedelta(minutes=int(minutes_ago))).strftime("%Y-%m-%d %H:%M:%S")


def seed(reset: bool = False) -> tuple[int, int]:
    dm_ops.init_db()
    inserted_contacts = 0
    inserted_messages = 0
    with dm_ops.get_conn() as conn:
        if reset:
            conn.execute("DELETE FROM messages WHERE external_message_id LIKE 'demo-%'")
            conn.execute("DELETE FROM dm_contacts WHERE external_user_id LIKE 'demo-%'")
        for index, spec in enumerate(CONTACTS, start=1):
            row = conn.execute(
                "SELECT id FROM dm_contacts WHERE platform=? AND account=? AND external_user_id=?",
                (spec["platform"], spec["account"], spec["external_user_id"]),
            ).fetchone()
            if row:
                contact_id = int(row["id"])
            else:
                last_at = _dt(spec["minutes_ago"])
                follow_up_at = _dt(spec["follow_up_minutes"])
                columns = (
                    "platform", "account", "external_user_id", "nickname", "is_group",
                    "segment", "intent", "stage", "source_content", "contact_info",
                    "traveler_count", "origin", "travel_date", "notes", "company_name",
                    "budget", "tags", "auto_reply_enabled", "first_seen_at", "last_message_at",
                    "last_inbound_at", "created_at", "updated_at", "unread_count",
                    "message_count", "pending_delivery", "owner_user_id", "owner_name",
                    "next_follow_up_at", "follow_up_status",
                )
                values = (
                    spec["platform"], spec["account"], spec["external_user_id"], spec["nickname"], 0,
                    spec["segment"], spec["intent"], spec["stage"], spec["source_content"],
                    spec["contact_info"], spec["traveler_count"], spec["origin"], spec["travel_date"],
                    spec["notes"], spec.get("company_name", ""), spec["budget"], spec["tags"], 1,
                    last_at, last_at, last_at, last_at, last_at, 0, 0, 0, 0, "",
                    follow_up_at, spec["follow_up_status"],
                )
                cur = conn.execute(
                    f"INSERT INTO dm_contacts({','.join(columns)}) "
                    f"VALUES({','.join('?' for _ in columns)})",
                    values,
                )
                contact_id = int(cur.lastrowid)
                inserted_contacts += 1
                conn.execute(
                    "INSERT INTO lead_stage_history(contact_id,from_stage,to_stage,note,actor_name,created_at) "
                    "VALUES(?,?,?,?,?,?)",
                    (contact_id, "", spec["stage"], "演示数据自动初始化", "system", last_at),
                )
            for message_index, (direction, content, status) in enumerate(spec["messages"], start=1):
                external_message_id = f"demo-{index}-{message_index}"
                exists = conn.execute(
                    "SELECT 1 FROM messages WHERE external_message_id=?",
                    (external_message_id,),
                ).fetchone()
                if exists:
                    continue
                minutes = spec["minutes_ago"] + (len(spec["messages"]) - message_index) * 9
                sent_at = _dt(minutes)
                conn.execute(
                    """INSERT INTO messages(
                        platform,account,msg_type,author,content,source_content,intent,status,reply_text,
                        created_at,sent_at,ingested_at,time_source,sort_at,sort_order,order_source,
                        contact_id,external_user_id,external_message_id,direction,delivery_status,
                        auto_reply_status,client_message_id
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        spec["platform"], spec["account"], "dm",
                        "云策旅行社" if direction == "outbound" else spec["nickname"],
                        content, spec["source_content"], spec["intent"], status, "",
                        sent_at, sent_at, sent_at, "demo", sent_at, index * 100 + message_index,
                        "sent_at" if direction == "inbound" else "local_outbox", contact_id,
                        spec["external_user_id"], external_message_id, direction,
                        "received" if direction == "inbound" else ("sent" if status == "sent" else "ready"),
                        "", f"demo-client-{index}-{message_index}",
                    ),
                )
                inserted_messages += 1
        conn.commit()
    return inserted_contacts, inserted_messages


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed YunCe portable demo data")
    parser.add_argument("--reset", action="store_true", help="replace bundled demo rows")
    args = parser.parse_args()
    contacts, messages = seed(reset=args.reset)
    print(f"YunCe demo ready: {contacts} contacts, {messages} messages inserted")


if __name__ == "__main__":
    main()
