# -*- coding: utf-8 -*-
"""Durable Webhook outbox regressions."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import event_bus


@pytest.fixture()
def isolated_event_bus(tmp_path: Path, monkeypatch):
    event_bus.stop_dispatcher()
    monkeypatch.setenv("FLOWOPS_EVENT_BUS_DB", str(tmp_path / "event_bus.db"))
    monkeypatch.setenv("FLOWOPS_WEBHOOK_DISPATCHER", "0")
    yield
    event_bus.stop_dispatcher()


def test_subscription_survives_a_fresh_process_view(isolated_event_bus):
    event_bus.subscribe("job.success", "https://example.com/hook", "secret")
    subscriptions = event_bus.list_subscriptions()
    assert len(subscriptions) == 1
    assert subscriptions[0]["event"] == "job.success"
    assert subscriptions[0]["url"] == "https://example.com/hook"
    assert "secret" not in subscriptions[0]


def test_subscription_rejects_plain_http(isolated_event_bus):
    with pytest.raises(ValueError, match="HTTPS"):
        event_bus.subscribe("job.success", "http://example.com/hook")
    assert event_bus.list_subscriptions() == []


def test_subscription_is_shared_with_an_executor_process(isolated_event_bus):
    event_bus.subscribe("job.success", "https://example.com/hook", "secret")
    code = (
        "import json,event_bus; "
        "print(json.dumps(event_bus.list_subscriptions(), ensure_ascii=False))"
    )
    env = {**os.environ, "FLOWOPS_WEBHOOK_DISPATCHER": "0"}
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    rows = json.loads(completed.stdout)
    assert len(rows) == 1
    assert rows[0]["event"] == "job.success"
    assert rows[0]["url"] == "https://example.com/hook"


def test_emit_is_persisted_before_network_delivery(isolated_event_bus, monkeypatch):
    event_bus.subscribe("lead.created", "https://example.com/hook", "secret")
    calls = []

    def fake_post(url, body, timeout=0, headers=None):
        calls.append((url, body, timeout, headers))

    monkeypatch.setattr(event_bus, "post_body", fake_post)
    queued = event_bus.emit("lead.created", {"contactId": 7})
    assert queued["queued"] == 1
    assert calls == []
    assert event_bus.outbox_stats().get("pending") == 1

    delivered = event_bus.dispatch_pending()
    assert delivered == {"delivered": 1, "failed": []}
    assert len(calls) == 1
    url, body, _timeout, headers = calls[0]
    assert url == "https://example.com/hook"
    assert json.loads(body) == {"event": "lead.created", "data": {"contactId": 7}}
    assert headers["X-FlowOps-Signature"] == event_bus.sign(body, "secret")
    assert event_bus.outbox_stats().get("delivered") == 1


def test_failed_delivery_retries_then_reaches_dead_letter(isolated_event_bus, monkeypatch):
    event_bus.subscribe("job.success", "https://example.com/hook", "")
    event_bus.emit("job.success", {"jobId": 1})

    def fail(*_args, **_kwargs):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(event_bus, "post_body", fail)
    monkeypatch.setattr(event_bus, "_MAX_ATTEMPTS", 1)
    result = event_bus.dispatch_pending()
    assert result["delivered"] == 0
    assert len(result["failed"]) == 1
    assert event_bus.outbox_stats().get("dead") == 1


def test_unsubscribe_stops_new_deliveries(isolated_event_bus):
    event_bus.subscribe("job.success", "https://example.com/hook")
    assert event_bus.unsubscribe("job.success", "https://example.com/hook") is True
    result = event_bus.emit("job.success", {"jobId": 2})
    assert result["queued"] == 0


def test_an_expired_worker_cannot_finish_a_row_owned_by_another_worker(isolated_event_bus):
    event_bus.subscribe("job.success", "https://example.com/hook")
    event_bus.emit("job.success", {"jobId": 3})
    first = event_bus._claim_batch(1)[0]
    with event_bus._connect() as conn:
        conn.execute(
            "UPDATE webhook_outbox SET claim_until='2000-01-01 00:00:00' WHERE id=?",
            (first["id"],),
        )
    second = event_bus._claim_batch(1)[0]
    assert second["claim_token"] != first["claim_token"]

    assert event_bus._finish_delivery(first) is False

    with event_bus._connect() as conn:
        row = conn.execute(
            "SELECT status,claim_token FROM webhook_outbox WHERE id=?", (first["id"],),
        ).fetchone()
    assert row["status"] == "delivering"
    assert row["claim_token"] == second["claim_token"]


def test_prune_removes_only_old_terminal_rows(isolated_event_bus):
    event_bus._ensure_schema()
    old = "2000-01-01 00:00:00"
    fresh = "2999-01-01 00:00:00"
    with event_bus._connect() as conn:
        for status, delivered_at, created_at in (
            ("delivered", old, old),
            ("dead", "", old),
            ("pending", "", old),
            ("delivering", "", old),
            ("delivered", fresh, fresh),
        ):
            conn.execute(
                """INSERT INTO webhook_outbox
                       (event,url,secret,body,status,claim_until,delivered_at,created_at)
                   VALUES('job.success','https://example.com/hook','',X'7b7d',?,?,?,?)""",
                (status, fresh, delivered_at, created_at),
            )

    assert event_bus.prune(keep_days=30) == 2
    assert event_bus.outbox_stats() == {"delivered": 1, "delivering": 1, "pending": 1}
