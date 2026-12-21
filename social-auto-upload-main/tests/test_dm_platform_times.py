import asyncio
import time

import pytest

import dm_ops
import douyin_dm_sync
import douyin_im_api
import platform_reply
from channels_dm_sync import _build_items as build_channels_items
from dm_platform_common import timestamp_text
from utils.account_serial import account_lease
from xiaohongshu_dm_sync import _chat_items as build_xhs_items


def _xhs_chat_message(timestamp=None):
    sixin = {
        "id": "xhs-message-1",
        "content": "你好",
        "senderId": "customer-1",
    }
    if timestamp is not None:
        sixin["createdAt"] = timestamp
    return {"sixinMessage": sixin}


def test_unknown_platform_timestamp_is_not_replaced_with_sync_time():
    assert timestamp_text(None) == ""
    assert timestamp_text("not-a-timestamp") == ""


def test_xiaohongshu_keeps_platform_receipt_time():
    items, skipped = build_xhs_items(
        {"chatId": "chat-1", "sixinChat": {"nickname": "客户"}},
        [_xhs_chat_message("2026-11-29T13:51:27+08:00")],
        {"userName": "account-1"},
        "account-1",
        0,
    )

    assert skipped == {}
    assert items[0]["sent_at"] == "2026-11-29 13:51:27"


def test_xiaohongshu_skips_messages_without_platform_time():
    items, skipped = build_xhs_items(
        {"chatId": "chat-1", "sixinChat": {"nickname": "客户"}},
        [_xhs_chat_message()],
        {"userName": "account-1"},
        "account-1",
        0,
    )

    assert items == []
    assert skipped == {"平台未提供有效消息时间": 1}


def _channels_message(timestamp=None):
    message = {
        "sessionId": "session-1",
        "sessionType": 1,
        "svrMsgId": "channels-message-1",
        "fromUsername": "customer-1",
        "textMsg": {"content": "你好"},
    }
    if timestamp is not None:
        message["ts"] = timestamp
    return message


def test_channels_keeps_platform_receipt_time():
    items, scanned, skipped = build_channels_items(
        [_channels_message("2026-11-29T13:51:27+08:00")],
        {"session-1": {"nickname": "客户"}},
        {"userName": "account-1"},
        "account-1",
        0,
        10,
    )

    assert scanned == 1
    assert skipped == {}
    assert items[0]["sent_at"] == "2026-11-29 13:51:27"


def test_channels_skips_messages_without_platform_time():
    items, scanned, skipped = build_channels_items(
        [_channels_message()],
        {"session-1": {"nickname": "客户"}},
        {"userName": "account-1"},
        "account-1",
        0,
        10,
    )

    assert items == []
    assert scanned == 0
    assert skipped == {"平台未提供有效消息时间": 1}


@pytest.mark.parametrize(
    ("platform", "time_source"),
    [("小红书", "xiaohongshu_api"), ("视频号", "channels_api")],
)
def test_platform_time_repairs_legacy_duplicate(
    tmp_path, monkeypatch, platform, time_source,
):
    monkeypatch.setattr(dm_ops, "DB", tmp_path / "ops_center.db")
    dm_ops.init_db()
    base = {
        "platform": platform,
        "account": "account-1",
        "external_user_id": "contact-1",
        "external_message_id": f"{time_source}-message-1",
        "author": "客户",
        "content": "你好",
        "direction": "inbound",
        "sent_at": "2026-11-29 10:00:00",
        "time_source": "legacy",
    }
    with dm_ops.get_conn() as connection:
        dm_ops._ingest_one(connection, base, allow_auto_reply=False)
        result = dm_ops._ingest_one(
            connection,
            {
                **base,
                "sent_at": "2026-11-29 13:51:27",
                "time_source": time_source,
            },
            allow_auto_reply=False,
        )

    assert result["duplicate"] is True
    with dm_ops.get_conn() as connection:
        row = connection.execute(
            "SELECT sent_at,time_source FROM messages WHERE external_message_id=?",
            (base["external_message_id"],),
        ).fetchone()
    assert row["sent_at"] == "2026-11-29 13:51:27"
    assert row["time_source"] == time_source


def test_douyin_unknown_time_messages_keep_platform_order(tmp_path, monkeypatch):
    monkeypatch.setattr(dm_ops, "DB", tmp_path / "ops_center.db")
    dm_ops.init_db()
    row = {
        "cid": "peer-1",
        "name": "客户",
        "unread": 0,
        "api_conversation_id": "0:1:peer-1:self-1",
        "conversation_type": 1,
        "conversation_short_id": "123",
        "peer_user_id": "peer-1",
    }
    history = [
        {"text": "第一条无时间", "direction": "inbound", "display_time": ""},
        {
            "text": "有时间的锚点", "direction": "inbound",
            "display_time": "2026-11-29 13:51",
            "sent_at": "2026-11-29 13:51:00",
        },
        {"text": "最后一条无时间", "direction": "inbound", "display_time": ""},
    ]

    items = douyin_dm_sync._history_items(row, history, {"userName": "账号"})

    assert [item["content"] for item in items] == [
        "第一条无时间", "有时间的锚点", "最后一条无时间",
    ]
    assert [item["sort_order"] for item in items] == [0, 1, 2]
    assert items[0]["sent_at"] is None
    assert items[2]["sent_at"] is None
    assert items[0]["sort_at"] == items[1]["sort_at"] == "2026-11-29 13:51:00"
    assert items[2]["sort_at"] == "2026-11-29 13:51:00"


def test_douyin_platform_sequence_is_independent_from_display_time():
    later = {
        "platform_sequence": "9002",
        "created_time_ms": 0,
        "external_message_id": "later",
    }
    earlier = {
        "platform_sequence": "9001",
        "created_time_ms": 0,
        "external_message_id": "earlier",
    }
    assert sorted([later, earlier], key=douyin_im_api.message_order_key) == [earlier, later]


def test_manual_reply_is_idempotent_by_client_message_id(tmp_path, monkeypatch):
    monkeypatch.setattr(dm_ops, "DB", tmp_path / "ops_center.db")
    dm_ops.init_db()
    with dm_ops.get_conn() as connection:
        result = dm_ops._ingest_one(connection, {
            "platform": "抖音",
            "account": "账号",
            "external_user_id": "peer-1",
            "external_message_id": "incoming-1",
            "content": "你好",
            "direction": "inbound",
            "sent_at": "2026-11-29 13:51:27",
            "time_source": "douyin_im_history",
        }, allow_auto_reply=False)
        contact_id = result["contact_id"]

    first = dm_ops._prepare_manual_reply(
        contact_id, "回复内容", client_message_id="client-1", guard=False,
    )
    second = dm_ops._prepare_manual_reply(
        contact_id, "回复内容", client_message_id="client-1", guard=False,
    )

    assert first == second
    with dm_ops.get_conn() as connection:
        rows = connection.execute(
            "SELECT id,client_message_id,delivery_status FROM messages "
            "WHERE direction='outbound'",
        ).fetchall()
    assert len(rows) == 1
    assert rows[0]["client_message_id"] == "client-1"
    assert rows[0]["delivery_status"] == "pending"


def test_account_lease_is_reentrant_in_same_thread(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWOPS_ACCOUNT_LEASE_DB", str(tmp_path / "leases.db"))
    started = time.monotonic()
    with account_lease("account:3:test", timeout=1):
        with account_lease("account:3:test", timeout=1) as nested:
            assert nested["reentrant"] is True
    assert time.monotonic() - started < 1


def test_delivery_uses_reentrant_account_lease(tmp_path, monkeypatch):
    monkeypatch.setattr(dm_ops, "DB", tmp_path / "ops_center.db")
    monkeypatch.setenv("FLOWOPS_ACCOUNT_LEASE_DB", str(tmp_path / "leases.db"))
    monkeypatch.setenv("FLOWOPS_ACCOUNT_MIN_INTERVAL", "0")
    monkeypatch.setenv("FLOWOPS_ACCOUNT_JITTER", "0")
    dm_ops.init_db()
    with dm_ops.get_conn() as connection:
        incoming = dm_ops._ingest_one(connection, {
            "platform": "抖音", "account": "test",
            "external_user_id": "peer", "external_message_id": "incoming",
            "content": "hello", "direction": "inbound",
            "sent_at": "2026-11-29 13:51:27",
        }, allow_auto_reply=False)
        contact = dict(connection.execute(
            "SELECT * FROM dm_contacts WHERE id=?", (incoming["contact_id"],),
        ).fetchone())
        out_id = dm_ops._insert_outbound(
            connection, contact, "reply", "replied", None,
            auto=False, client_message_id="client-lock",
        )

    def fake_send(account_name, author, text, **kwargs):
        with account_lease("account:3:test", timeout=1) as nested:
            assert nested["reentrant"] is True
        return {
            "client_message_id": "client-lock",
            "platform_message_id": "7356630277431473716",
            "sent_at": "2026-11-29 15:00:00",
            "ack_status": 0,
        }

    monkeypatch.setattr(platform_reply, "send_douyin", fake_send)
    started = time.monotonic()
    result = dm_ops._deliver_outbound(out_id, {
        "platform": "抖音", "account": "test", "nickname": "客户",
        "external_user_id": "peer", "text": "reply",
        "client_message_id": "client-lock",
    }, {"outbound_webhook": ""})

    assert time.monotonic() - started < 2
    assert result["delivery_status"] == "sent"


class _FakeSendClient(douyin_im_api.DouyinImClient):
    def __init__(self):
        super().__init__(page=None)
        self.payload = b""

    async def ensure_identity(self):
        return "self-1"

    async def get_conversation_ticket(self, conversation):
        return "ticket-1"

    async def _request(self, url, outer_command, request_field, payload, **kwargs):
        self.payload = payload
        return (
            douyin_im_api._pb_int(1, 7356630277431473716)
            + douyin_im_api._pb_int(3, 0)
            + douyin_im_api._pb_bytes(4, "client-1"),
            [],
        )


def test_douyin_send_requires_server_ack_and_returns_platform_message_id():
    client = _FakeSendClient()
    result = asyncio.run(client.send_text({
        "conversation_id": "0:1:peer:self",
        "conversation_type": 1,
        "conversation_short_id": 123,
        "peer_user_id": "peer",
    }, "你好", "client-1"))

    assert result["delivery_status"] == "sent"
    assert result["platform_message_id"] == "7356630277431473716"
    assert result["client_message_id"] == "client-1"
    assert result["ack_status"] == 0


def test_douyin_send_rejects_business_failure():
    ack = douyin_im_api.decode_send_ack(
        douyin_im_api._pb_int(3, 3)
        + douyin_im_api._pb_bytes(4, "client-1")
        + douyin_im_api._pb_bytes(6, "内容未通过审核"),
    )

    assert ack["verified"] is False
    assert ack["status"] == 3
    assert ack["reason"] == "内容未通过审核"
