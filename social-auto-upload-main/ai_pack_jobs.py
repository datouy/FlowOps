# -*- coding: utf-8 -*-
"""AI 多平台内容包后台任务与缓存。"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import threading
import traceback
from pathlib import Path

from conf import BASE_DIR
import ai_content
from db_utils import connect, record_schema_version
import runtime_guard

DB = Path(BASE_DIR) / "db" / "ai_pack_jobs.db"
_queue: queue.Queue[int] = queue.Queue()
_worker_started = False
_lock = threading.Lock()
_state = {"processed": 0, "failed": 0, "queueSize": 0}


def get_conn():
    return connect(DB, timeout=30)


def init_db():
    with get_conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS pack_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cache_key TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            progress INTEGER DEFAULT 0,
            result TEXT DEFAULT '',
            error TEXT DEFAULT '',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            started_at DATETIME,
            finished_at DATETIME,
            request_json TEXT DEFAULT '{}',
            caller TEXT DEFAULT '',
            attempts INTEGER DEFAULT 0)""")
        columns = {row["name"] for row in c.execute("PRAGMA table_info(pack_jobs)").fetchall()}
        for name, ddl in (
            ("started_at", "DATETIME"),
            ("request_json", "TEXT DEFAULT '{}'"),
            ("caller", "TEXT DEFAULT ''"),
            ("attempts", "INTEGER DEFAULT 0"),
            ("lease_token", "TEXT NOT NULL DEFAULT ''"),
            ("lease_until", "REAL DEFAULT 0"),
        ):
            if name not in columns:
                c.execute(f"ALTER TABLE pack_jobs ADD COLUMN {name} {ddl}")
        c.execute("CREATE INDEX IF NOT EXISTS idx_pack_cache ON pack_jobs(cache_key, status)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_pack_created ON pack_jobs(created_at)")
        record_schema_version(c, "ai_pack_jobs", 1)


init_db()


def cache_key(data: dict) -> str:
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def start(data: dict, caller: str = "") -> dict:
    key = cache_key(data)
    with get_conn() as c:
        cached = c.execute("""SELECT * FROM pack_jobs WHERE cache_key=? AND caller=? AND status='success'
            AND datetime(finished_at) >= datetime('now', '-1 day')
            ORDER BY id DESC LIMIT 1""", (key, str(caller or 'local'))).fetchone()
        if cached:
            return {"cached": True, "id": cached["id"], "result": json.loads(cached["result"] or "{}")}
        existing = c.execute("""SELECT id FROM pack_jobs WHERE cache_key=? AND caller=?
            AND status IN ('pending','running') ORDER BY id DESC LIMIT 1""", (key, str(caller or 'local'))).fetchone()
        if existing:
            return {"cached": False, "id": int(existing["id"])}
        cur = c.execute(
            "INSERT INTO pack_jobs (cache_key,request_json,caller) VALUES (?,?,?)",
            (key, json.dumps(data, ensure_ascii=False), caller),
        )
        job_id = cur.lastrowid
    if os.environ.get("FLOWOPS_DISABLE_BACKGROUND", "0").lower() not in {"1", "true", "yes", "on"}:
        start_runtime()
        _queue.put(int(job_id))
    return {"cached": False, "id": job_id}


def _lease_seconds() -> float:
    import os as _os
    try:
        return max(30.0, float(_os.environ.get('FLOWOPS_AI_PACK_LEASE_SECONDS', '300') or 300))
    except ValueError:
        return 300.0


def _run(job_id: int, data: dict | None = None, caller: str = '', lease_token: str = ''):
    import time as _time
    import uuid as _uuid
    token = lease_token or _uuid.uuid4().hex
    with get_conn() as c:
        cur = c.execute(
            "UPDATE pack_jobs SET status='running',attempts=attempts+1,started_at=COALESCE(started_at,CURRENT_TIMESTAMP),error='',lease_token=?,lease_until=? WHERE id=? AND status='pending'",
            (token, _time.time() + _lease_seconds(), int(job_id)),
        )
        if not int(cur.rowcount or 0):
            return None
        row = c.execute('SELECT request_json,caller FROM pack_jobs WHERE id=?', (int(job_id),)).fetchone()
    if row is not None:
        data = json.loads(row['request_json'] or '{}')
        caller = str(row['caller'] or caller or 'local')

    stop_hb = threading.Event()
    def _hb():
        while not stop_hb.wait(min(20.0, _lease_seconds() / 4)):
            with get_conn() as c:
                c.execute(
                    "UPDATE pack_jobs SET lease_until=? WHERE id=? AND status='running' AND lease_token=?",
                    (_time.time() + _lease_seconds(), int(job_id), token),
                )
    threading.Thread(target=_hb, name=f'ai-pack-hb-{job_id}', daemon=True).start()

    def progress(value: int):
        with get_conn() as c:
            c.execute(
                "UPDATE pack_jobs SET progress=? WHERE id=? AND status='running' AND lease_token=?",
                (int(value), int(job_id), token),
            )

    progress(2)
    try:
        result = ai_content.generate_pack(data, progress_cb=progress, caller=caller)
        with get_conn() as c:
            cur = c.execute(
                "UPDATE pack_jobs SET status='success', progress=100, result=?, finished_at=CURRENT_TIMESTAMP, lease_token='', lease_until=0 WHERE id=? AND status='running' AND lease_token=?",
                (json.dumps(result, ensure_ascii=False), int(job_id), token),
            )
            if int(cur.rowcount or 0):
                with _lock:
                    _state['processed'] += 1
        return result
    except Exception as exc:
        traceback.print_exc()
        with get_conn() as c:
            cur = c.execute(
                "UPDATE pack_jobs SET status='failed', error=?, finished_at=CURRENT_TIMESTAMP, lease_token='', lease_until=0 WHERE id=? AND status='running' AND lease_token=?",
                (str(exc)[:800], int(job_id), token),
            )
        if int(cur.rowcount or 0):
            try:
                from notify_ops import notify
                notify('AI 内容包生成失败', '任务 #%s：%s' % (job_id, str(exc)[:300]), 'error')
            except Exception:
                pass
            with _lock:
                _state['failed'] += 1
        return None
    finally:
        stop_hb.set()


def _worker(worker_tag: str = '0') -> None:
    beat_name = f'ai-pack-runner-{worker_tag}'
    runtime_guard.register(
        beat_name, description=f'AI 多平台内容包后台生成 worker {worker_tag}',
        interval=60, launcher=lambda: _restart_worker(worker_tag),
    )
    while True:
        try:
            job_id = _queue.get(timeout=15)
        except queue.Empty:
            runtime_guard.beat(beat_name)
            continue
        with _lock:
            _state['queueSize'] = _queue.qsize()
        try:
            _run(int(job_id))
            runtime_guard.beat(beat_name)
        except Exception:
            traceback.print_exc()
            runtime_guard.beat(beat_name, ok=False, error='worker exception')
        finally:
            _queue.task_done()


def _recover_interrupted() -> int:
    import time as _time
    now_ts = _time.time()
    changed = 0
    with get_conn() as c:
        rows = c.execute(
            "SELECT id,attempts FROM pack_jobs WHERE status='running' AND COALESCE(lease_until,0) < ?",
            (now_ts,),
        ).fetchall()
        for row in rows:
            if int(row['attempts'] or 0) >= 2:
                cur = c.execute(
                    "UPDATE pack_jobs SET status='failed',error='服务重启且重试次数已用尽',finished_at=CURRENT_TIMESTAMP,lease_token='',lease_until=0 WHERE id=? AND status='running' AND COALESCE(lease_until,0)<?",
                    (row['id'], now_ts),
                )
            else:
                cur = c.execute(
                    "UPDATE pack_jobs SET status='pending',started_at=NULL,error='服务重启，等待恢复',lease_token='',lease_until=0 WHERE id=? AND status='running' AND COALESCE(lease_until,0)<?",
                    (row['id'], now_ts),
                )
            changed += int(cur.rowcount or 0)
        pending = [int(row[0]) for row in c.execute(
            'SELECT id FROM pack_jobs WHERE status=\'pending\' ORDER BY id'
        ).fetchall()]
    for job_id in pending:
        _queue.put(job_id)
    return changed


def start_runtime() -> bool:
    global _worker_started
    with _lock:
        if _worker_started:
            return False
        _worker_started = True
    _recover_interrupted()
    threading.Thread(target=_worker, args=('0',), name='ai-pack-runner', daemon=True).start()
    return True


def _restart_worker(worker_tag: str = 'restarted'):
    thread = threading.Thread(target=_worker, args=(worker_tag,), name='ai-pack-runner-restarted', daemon=True)
    thread.start()
    return thread


def worker_status() -> dict:
    with _lock:
        return dict(_state)


def can_access_job(row: dict, caller: str, is_admin: bool = False) -> bool:
    if is_admin or str(caller or '') in ('', 'local'):
        return True
    return str(row.get('caller') or '') == str(caller)


def status(job_id: int, caller: str | None = None, is_admin: bool = False) -> dict | None:
    with get_conn() as c:
        row = c.execute("SELECT * FROM pack_jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    if caller is not None and not can_access_job(d, caller, is_admin):
        return None
    d.pop('request_json', None)
    d.pop('caller', None)
    d.pop('lease_token', None)
    d['result'] = json.loads(d['result']) if d.get('result') else None
    return d


def clear_cache() -> int:
    """删除 7 天前的缓存任务。"""
    with get_conn() as c:
        cutoff = c.execute("SELECT datetime('now', '-7 days')").fetchone()[0]
        cur = c.execute(
            "DELETE FROM pack_jobs WHERE created_at<? AND status IN ('success','failed','cancelled')",
            (cutoff,),
        )
        return cur.rowcount
