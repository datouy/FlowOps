# -*- coding: utf-8 -*-
"""Durable event bus and signed Webhook delivery.

Subscriptions and deliveries live in the shared ``db/event_bus.db`` database, so
the web process and a separate publish executor observe the same state. Events
are appended to an outbox before any network call; the dispatcher uses a claim
lease so a crash leaves a retryable delivery instead of silently losing it.
"""
from __future__ import annotations

import atexit
import hashlib
import hmac as hmac_lib
import json
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from loguru import logger

from conf import BASE_DIR
from db_utils import connect as db_connect
from utils.safe_outbound import post_body, validate_outbound_url


_LOCAL: dict[str, list[Callable]] = {}
_GUARD = threading.Lock()
_DISPATCHER_GUARD = threading.Lock()
_DISPATCHER: threading.Thread | None = None
_WAKE = threading.Event()
_STOP = threading.Event()
_CLAIM_SECONDS = 60
_MAX_ATTEMPTS = int(os.environ.get("FLOWOPS_WEBHOOK_MAX_ATTEMPTS", "8") or 8)


def db_path() -> Path:
    override = str(os.environ.get("FLOWOPS_EVENT_BUS_DB") or "").strip()
    return Path(override) if override else Path(BASE_DIR) / "db" / "event_bus.db"


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _stamp(moment: datetime | None = None) -> str:
    return (moment or _now()).strftime("%Y-%m-%d %H:%M:%S")


def _connect():
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return db_connect(path)


def _ensure_schema() -> None:
    with _connect() as conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS webhook_subscriptions (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   event TEXT NOT NULL,
                   url TEXT NOT NULL,
                   secret TEXT NOT NULL DEFAULT '',
                   active INTEGER NOT NULL DEFAULT 1,
                   created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                   updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                   UNIQUE(event, url)
               )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS webhook_outbox (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   event TEXT NOT NULL,
                   url TEXT NOT NULL,
                   secret TEXT NOT NULL DEFAULT '',
                   body BLOB NOT NULL,
                   status TEXT NOT NULL DEFAULT 'pending',
                   attempts INTEGER NOT NULL DEFAULT 0,
                   claim_token TEXT NOT NULL DEFAULT '',
                   claim_until TEXT NOT NULL DEFAULT '',
                   next_attempt_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                   last_error TEXT NOT NULL DEFAULT '',
                   created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                   delivered_at TEXT NOT NULL DEFAULT ''
               )"""
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_webhook_outbox_due "
            "ON webhook_outbox(status, next_attempt_at, id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_webhook_subscriptions_event "
            "ON webhook_subscriptions(event, active)"
        )


def subscribe(event: str, url: str, secret: str = "") -> None:
    """Create or update a durable subscription."""
    event = str(event or "").strip()
    url = str(url or "").strip()
    if not event or not url:
        raise ValueError("event 和 url 不能为空")
    if urlsplit(url).scheme.lower() != "https":
        raise ValueError("Webhook 只接受公网 HTTPS 地址")
    validate_outbound_url(url)
    _ensure_schema()
    with _connect() as conn:
        conn.execute(
            """INSERT INTO webhook_subscriptions(event,url,secret,active,updated_at)
               VALUES(?,?,?,1,CURRENT_TIMESTAMP)
               ON CONFLICT(event,url) DO UPDATE SET
                 secret=excluded.secret, active=1, updated_at=CURRENT_TIMESTAMP""",
            (event, url, secret or ""),
        )
    start_dispatcher()


def unsubscribe(event: str, url: str) -> bool:
    event = str(event or "").strip()
    url = str(url or "").strip()
    if not event or not url:
        return False
    _ensure_schema()
    with _connect() as conn:
        cursor = conn.execute(
            "UPDATE webhook_subscriptions SET active=0, updated_at=CURRENT_TIMESTAMP "
            "WHERE event=? AND url=? AND active=1",
            (event, url),
        )
        return cursor.rowcount > 0


def list_subscriptions() -> list[dict]:
    _ensure_schema()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id,event,url,active,created_at,updated_at "
            "FROM webhook_subscriptions ORDER BY id"
        ).fetchall()
    return [dict(row) for row in rows]


def on(event: str, fn: Callable) -> None:
    """Register a process-local listener, retained for existing callers."""
    with _GUARD:
        _LOCAL.setdefault(str(event or "").strip(), []).append(fn)


def sign(body: bytes, secret: str) -> str:
    return hmac_lib.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _dispatch_local(event: str, payload: dict) -> None:
    with _GUARD:
        listeners = list(_LOCAL.get(event, []))
    for fn in listeners:
        try:
            fn(payload)
        except Exception as exc:
            logger.warning("Webhook local listener failed for {}: {}", event, exc)


def emit(
    event: str,
    payload: dict,
    timeout: float = 8.0,
    *,
    flush: bool = False,
) -> dict:
    """Append an event to the durable outbox and optionally dispatch now."""
    event = str(event or "").strip()
    if not event:
        raise ValueError("event 不能为空")
    body = json.dumps(
        {"event": event, "data": payload},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    _dispatch_local(event, payload)
    _ensure_schema()
    with _connect() as conn:
        subscriptions = conn.execute(
            "SELECT url,secret FROM webhook_subscriptions WHERE event=? AND active=1",
            (event,),
        ).fetchall()
        queued = 0
        for subscription in subscriptions:
            conn.execute(
                """INSERT INTO webhook_outbox
                       (event,url,secret,body,status,attempts,next_attempt_at)
                   VALUES(?,?,?,?,'pending',0,CURRENT_TIMESTAMP)""",
                (event, str(subscription["url"]), str(subscription["secret"] or ""), body),
            )
            queued += 1
    result = {"event": event, "queued": queued, "delivered": 0, "failed": []}
    if flush and queued:
        dispatched = dispatch_pending(limit=max(queued, 1), timeout=timeout)
        result["delivered"] = dispatched["delivered"]
        result["failed"] = dispatched["failed"]
    else:
        start_dispatcher()
        _WAKE.set()
    return result


def _claim_batch(limit: int) -> list[dict]:
    token = uuid.uuid4().hex
    now = _now()
    claim_until = _stamp(now + timedelta(seconds=_CLAIM_SECONDS))
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            """SELECT id,event,url,secret,body,attempts
               FROM webhook_outbox
               WHERE (status='pending' AND next_attempt_at<=CURRENT_TIMESTAMP)
                  OR (status='delivering' AND claim_until<=CURRENT_TIMESTAMP)
               ORDER BY id LIMIT ?""",
            (max(1, int(limit)),),
        ).fetchall()
        ids = [int(row["id"]) for row in rows]
        if ids:
            placeholders = ",".join("?" for _ in ids)
            conn.execute(
                f"UPDATE webhook_outbox SET status='delivering', claim_token=?, "
                f"claim_until=? WHERE id IN ({placeholders})",
                (token, claim_until, *ids),
            )
        conn.commit()
    claimed = [dict(row) for row in rows]
    # The SELECT happens before the ownership update, so attach the token that
    # the current worker actually received. Completion updates are conditional
    # on this token and cannot overwrite a newer owner after lease recovery.
    for row in claimed:
        row["claim_token"] = token
    return claimed


def _finish_delivery(row: dict, *, error: str = "") -> bool:
    claim_token = str(row.get("claim_token") or "")
    if not claim_token:
        return False
    if not error:
        with _connect() as conn:
            cursor = conn.execute(
                """UPDATE webhook_outbox
                   SET status='delivered', claim_token='', claim_until='',
                       last_error='', delivered_at=CURRENT_TIMESTAMP
                   WHERE id=? AND claim_token=? AND status='delivering'
               """,
                (int(row["id"]), claim_token),
            )
        return cursor.rowcount > 0

    attempts = int(row.get("attempts") or 0) + 1
    terminal = attempts >= _MAX_ATTEMPTS
    delay = min(3600, 2 ** min(attempts, 10))
    next_attempt = _stamp(_now() + timedelta(seconds=delay))
    with _connect() as conn:
        cursor = conn.execute(
            """UPDATE webhook_outbox
               SET status=?, attempts=?, claim_token='', claim_until='',
                   next_attempt_at=?, last_error=?
               WHERE id=? AND claim_token=? AND status='delivering'
           """,
            (
                "dead" if terminal else "pending",
                attempts,
                next_attempt,
                str(error)[:500],
                int(row["id"]),
                claim_token,
            ),
        )
    return cursor.rowcount > 0


def dispatch_pending(limit: int = 50, timeout: float = 8.0) -> dict:
    """Deliver due outbox rows once. Safe to call from multiple processes."""
    _ensure_schema()
    delivered = 0
    failed: list[str] = []
    for row in _claim_batch(limit):
        headers = {
            "Content-Type": "application/json",
            "X-FlowOps-Event": str(row["event"]),
            "X-FlowOps-Delivery": str(row["id"]),
            "X-FlowOps-Attempt": str(int(row.get("attempts") or 0) + 1),
        }
        if row.get("secret"):
            headers["X-FlowOps-Signature"] = sign(bytes(row["body"]), str(row["secret"]))
        try:
            post_body(str(row["url"]), bytes(row["body"]), timeout=timeout, headers=headers)
        except Exception as exc:
            message = f"{row['url']}: {str(exc)[:200]}"
            if _finish_delivery(row, error=message):
                failed.append(message)
        else:
            if _finish_delivery(row):
                delivered += 1
    return {"delivered": delivered, "failed": failed}


def outbox_stats() -> dict:
    _ensure_schema()
    with _connect() as conn:
        rows = conn.execute(
            "SELECT status,COUNT(*) AS n FROM webhook_outbox GROUP BY status"
        ).fetchall()
    return {str(row["status"]): int(row["n"]) for row in rows}


def prune(keep_days: int = 30) -> int:
    """Delete terminal outbox rows older than the retention window."""
    keep_days = max(1, int(keep_days or 30))
    cutoff = _stamp(_now() - timedelta(days=keep_days))
    _ensure_schema()
    with _connect() as conn:
        cursor = conn.execute(
            """DELETE FROM webhook_outbox
               WHERE (status='delivered' AND delivered_at<>'' AND delivered_at<?)
                  OR (status='dead' AND created_at<?)""",
            (cutoff, cutoff),
        )
        return int(cursor.rowcount or 0)


def _dispatcher_loop() -> None:
    while not _STOP.is_set():
        _WAKE.wait(2.0)
        _WAKE.clear()
        if _STOP.is_set():
            return
        try:
            dispatch_pending()
        except Exception as exc:
            logger.warning("Webhook dispatcher iteration failed: {}", exc)


def start_dispatcher() -> None:
    if str(os.environ.get("FLOWOPS_WEBHOOK_DISPATCHER", "1")).lower() in {"0", "false", "off"}:
        return
    global _DISPATCHER
    with _DISPATCHER_GUARD:
        if _DISPATCHER is not None and _DISPATCHER.is_alive():
            return
        _STOP.clear()
        _DISPATCHER = threading.Thread(
            target=_dispatcher_loop,
            name="webhook-dispatcher",
            daemon=True,
        )
        _DISPATCHER.start()


def stop_dispatcher(timeout: float = 2.0) -> None:
    global _DISPATCHER
    _STOP.set()
    _WAKE.set()
    with _DISPATCHER_GUARD:
        thread = _DISPATCHER
        _DISPATCHER = None
    if thread is not None and thread.is_alive():
        thread.join(timeout=max(0.1, float(timeout)))


atexit.register(stop_dispatcher)
