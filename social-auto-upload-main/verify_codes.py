# -*- coding: utf-8 -*-
"""短信验证码桥接：SQLite 持久化，Web 进程与 Executor 进程跨进程共享。"""
from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path

from db_utils import connect

MAX_REQUEST_AGE_SECONDS = 30 * 60
TERMINAL_RETENTION_SECONDS = 15 * 60

_lock = threading.Lock()
_events: dict[str, threading.Event] = {}
_context = threading.local()
_schema_ready: set[str] = set()
_PUBLIC_KEYS = (
    "id", "job_id", "title", "file_name", "platform", "account_file",
    "account_name", "status", "message", "error", "resend_requested",
    "created_at", "updated_at",
)


def _db_path() -> Path:
    configured = str(os.environ.get("FLOWOPS_VERIFY_DB") or "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    import publish_jobs

    return Path(publish_jobs.DB)


def _conn():
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path, timeout=15)
    key = str(path)
    if key not in _schema_ready:
        conn.execute("""CREATE TABLE IF NOT EXISTS verify_requests (
            id TEXT PRIMARY KEY, job_id INTEGER, title TEXT DEFAULT "",
            file_name TEXT DEFAULT "", platform TEXT DEFAULT "",
            account_file TEXT DEFAULT "", account_name TEXT DEFAULT "",
            status TEXT DEFAULT "pending", message TEXT DEFAULT "",
            error TEXT DEFAULT "", code TEXT DEFAULT "",
            resend_requested INTEGER DEFAULT 0, created_at REAL DEFAULT 0, updated_at REAL DEFAULT 0
        )""".replace(chr(34)*2, "''").replace(chr(34), "'"))
        conn.execute("CREATE INDEX IF NOT EXISTS idx_verify_status_created ON verify_requests(status, created_at)")
        conn.commit()
        _schema_ready.add(key)
    return conn


def _snapshot(row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    out = {k: d.get(k) for k in _PUBLIC_KEYS}
    out["resend_requested"] = bool(d.get("resend_requested"))
    return out


def _get_row(conn, request_id: str):
    return conn.execute("SELECT * FROM verify_requests WHERE id=?", (str(request_id or ""),)).fetchone()


def _prune_expired_conn(conn, now: float) -> None:
    cutoff_terminal = now - TERMINAL_RETENTION_SECONDS
    cutoff_any = now - MAX_REQUEST_AGE_SECONDS
    conn.execute(
        "DELETE FROM verify_requests WHERE (status IN ('resolved','cancelled') AND updated_at < ?) OR updated_at < ?",
        (cutoff_terminal, cutoff_any),
    )
    conn.commit()


def set_job_context(job_id=None, title="", platform="", file_name=""):
    _context.job_id = job_id
    _context.title = title or ""
    _context.platform = platform or ""
    _context.file_name = file_name or ""


def clear_job_context():
    for attr in ("job_id", "title", "platform", "file_name"):
        try:
            delattr(_context, attr)
        except AttributeError:
            pass


def is_backend_mode():
    return os.environ.get("FLOWOPS_BACKEND") == "1"


def _job_context():
    return {
        "job_id": getattr(_context, "job_id", None),
        "title": getattr(_context, "title", ""),
        "platform": getattr(_context, "platform", ""),
        "file_name": getattr(_context, "file_name", ""),
    }


def create_request(platform="", account_file="", account_name=""):
    now = time.time()
    ctx = _job_context()
    account_file = str(account_file or "")
    with _lock:
        with _conn() as conn:
            _prune_expired_conn(conn, now)
            existing = conn.execute(
                "SELECT * FROM verify_requests WHERE status IN ('pending','submitted','verifying') "
                "AND COALESCE(job_id,0)=COALESCE(?,0) AND account_file=? AND updated_at>? "
                "ORDER BY created_at DESC LIMIT 1",
                (ctx["job_id"], account_file, now - MAX_REQUEST_AGE_SECONDS),
            ).fetchone()
            if existing is not None:
                _events.setdefault(existing["id"], threading.Event())
                return _snapshot(existing)
            request_id = uuid.uuid4().hex
            conn.execute(
                "INSERT INTO verify_requests (id,job_id,title,file_name,platform,account_file,account_name,"
                "status,message,error,code,resend_requested,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (request_id, ctx["job_id"], ctx["title"], ctx["file_name"],
                 platform or ctx["platform"] or "抖音", account_file, account_name or "",
                 "pending", "平台要求短信验证，请查看手机短信并输入验证码", "", "", 0, now, now),
            )
            conn.commit()
            row = _get_row(conn, request_id)
        _events[request_id] = threading.Event()
        return _snapshot(row)


def latest_pending():
    now = time.time()
    with _lock:
        with _conn() as conn:
            _prune_expired_conn(conn, now)
            row = conn.execute(
                "SELECT * FROM verify_requests WHERE status=? AND updated_at>? ORDER BY created_at ASC LIMIT 1",
                ("pending", now - MAX_REQUEST_AGE_SECONDS),
            ).fetchone()
            return _snapshot(row)


def get_request(request_id: str) -> dict | None:
    with _conn() as conn:
        return _snapshot(_get_row(conn, request_id))


def prune_expired() -> int:
    now = time.time()
    with _lock, _conn() as conn:
        before = conn.execute("SELECT COUNT(*) FROM verify_requests").fetchone()[0]
        _prune_expired_conn(conn, now)
        after = conn.execute("SELECT COUNT(*) FROM verify_requests").fetchone()[0]
        return max(0, int(before) - int(after))


def submit_code(request_id, code):
    now = time.time()
    with _lock:
        with _conn() as conn:
            row = _get_row(conn, request_id)
            if row is None:
                return False, "验证码请求不存在或已结束"
            if row["status"] != "pending":
                return False, "该验证码请求已处理，请等待最新弹窗"
            cur = conn.execute(
                "UPDATE verify_requests SET code=?, status='submitted', error='', updated_at=? WHERE id=? AND status='pending'",
                (str(code or ""), now, str(request_id)),
            )
            conn.commit()
            if not cur.rowcount:
                return False, "该验证码请求已处理"
        event = _events.get(str(request_id))
        if event is not None:
            event.set()
        return True, ""


def poll_code(request_id):
    with _lock:
        with _conn() as conn:
            row = _get_row(conn, request_id)
            if row is None or row["status"] != "submitted":
                return ""
            code = str(row["code"] or "")
            cur = conn.execute(
                "UPDATE verify_requests SET code='', status='verifying', updated_at=? WHERE id=? AND status='submitted'",
                (time.time(), str(request_id)),
            )
            conn.commit()
            return code if cur.rowcount else ""


def report_result(request_id, success, error=""):
    now = time.time()
    with _lock, _conn() as conn:
        if success:
            conn.execute(
                "UPDATE verify_requests SET status='resolved', code='', error='', resend_requested=0, updated_at=? WHERE id=?",
                (now, str(request_id)),
            )
        else:
            conn.execute(
                "UPDATE verify_requests SET status='pending', code='', error=?, resend_requested=1, updated_at=? WHERE id=?",
                (error or "验证码验证失败，请重新输入", now, str(request_id)),
            )
        conn.commit()


def request_resend(request_id):
    with _lock, _conn() as conn:
        row = _get_row(conn, request_id)
        if row is None:
            return False, "验证码请求不存在或已结束"
        if row["status"] != "pending":
            return False, "当前无需重新发送验证码"
        conn.execute(
            "UPDATE verify_requests SET resend_requested=1, error='', updated_at=? WHERE id=? AND status='pending'",
            (time.time(), str(request_id)),
        )
        conn.commit()
        return True, ""


def consume_resend(request_id):
    with _lock, _conn() as conn:
        cur = conn.execute(
            "UPDATE verify_requests SET resend_requested=0, updated_at=? WHERE id=? AND resend_requested=1",
            (time.time(), str(request_id)),
        )
        conn.commit()
        return bool(cur.rowcount)


def cancel_job_requests(job_id, reason=""):
    if job_id is None:
        return
    now = time.time()
    with _lock, _conn() as conn:
        conn.execute(
            "UPDATE verify_requests SET status='cancelled', error=COALESCE(NULLIF(?,''), error), updated_at=? WHERE job_id=? AND status NOT IN ('resolved','cancelled')",
            (str(reason or ""), now, job_id),
        )
        conn.commit()
