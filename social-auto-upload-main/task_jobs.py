# -*- coding: utf-8 -*-
"""本地可恢复异步任务队列（SQLite + 单进程 worker）。"""
from __future__ import annotations

import json
import os
import queue
import threading
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable

from flask import Blueprint, jsonify, request

from conf import BASE_DIR
from db_utils import connect, record_schema_version
import access_scope
import runtime_config
import runtime_guard

DB = Path(BASE_DIR) / "db" / "async_tasks.db"
MAX_ATTEMPTS = 2
TASK_RETENTION_DAYS = 30

status = {"started": False, "processed": 0, "failed": 0, "queueSize": 0}
_lock = threading.Lock()
_queue: queue.Queue[str] = queue.Queue()
_workers_started = False
_runner_registry: dict[str, Callable] = {}
_terminal_hooks: dict[str, Callable[[dict, str, str], None]] = {}

#: 短任务（私信/N 秒级动作）允许的最长执行时间。超过即判定卡死并回收。
#: 这类任务会长期占用账号租约，卡住后所有后续发送都要排到超时。
_SHORT_RUNNING_KINDS = frozenset({"dm.reply", "dm.media", "dm.ai_draft"})


def _parse_seconds(raw: str | None, default: int) -> int:
    try:
        value = int(str(raw or "").strip())
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


#: 默认 10 分钟；<=0 关闭回收
TASK_STALE_SECONDS = _parse_seconds(os.environ.get("FLOWOPS_TASK_STALE_SECONDS"), 600)


class TaskCancelled(RuntimeError):
    pass


def terminal_hook(kind: str):
    """注册任务终态回调：``fn(task_row, terminal_status, error)``。

    只在**终态**（success / failed / cancelled）触发，重试回到 pending 不触发。
    用于把结果回写到业务表（例如把仍停在 pending 的私信标成 failed），
    否则前端会一直显示「发送中」。
    """
    def decorator(fn):
        _terminal_hooks[str(kind)] = fn
        return fn
    return decorator


def _notify_terminal(task: dict, terminal_status: str, error: str = "") -> None:
    fn = _terminal_hooks.get(str(task.get("kind") or ""))
    if fn is None:
        return
    try:
        fn(task, terminal_status, error)
    except Exception:
        traceback.print_exc()


def get_conn():
    return connect(DB, timeout=30)


def init_db() -> None:
    with get_conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS async_task_jobs (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            owner TEXT NOT NULL DEFAULT '',
            scope_json TEXT NOT NULL DEFAULT '[]',
            params_json TEXT NOT NULL DEFAULT '{}',
            result_json TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            progress INTEGER NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            started_at DATETIME,
            finished_at DATETIME,
            lease_token TEXT NOT NULL DEFAULT '',
            lease_until REAL DEFAULT 0
        )""")
        cols = {str(r['name']) for r in c.execute('PRAGMA table_info(async_task_jobs)').fetchall()}
        for _col, _ddl in (('lease_token', "TEXT NOT NULL DEFAULT ''"), ('lease_until', 'REAL DEFAULT 0')):
            if _col not in cols:
                c.execute(f'ALTER TABLE async_task_jobs ADD COLUMN {_col} {_ddl}')
        c.execute("""CREATE INDEX IF NOT EXISTS idx_async_task_status
            ON async_task_jobs(status, created_at)""")
        c.execute("""CREATE INDEX IF NOT EXISTS idx_async_task_owner
            ON async_task_jobs(owner, created_at)""")
        record_schema_version(c, "async_tasks", 2)


init_db()


def runner(kind: str):
    def decorator(fn):
        _runner_registry[str(kind)] = fn
        return fn
    return decorator


def _identity_snapshot() -> dict | None:
    identity = access_scope.current_identity()
    if identity is None:
        return None
    return {
        "user": str(identity.get("user") or ""),
        "role": str(identity.get("role") or ""),
        "scope": list(identity.get("scope") or []),
        "scope_mode": str(identity.get("scope_mode") or ""),
        "permissions": list(identity.get("permissions") or []),
        "source": str(identity.get("source") or ""),
        "user_id": int(identity.get("user_id") or identity.get("id") or 0),
    }


def _identity_meta() -> tuple[str, list[str]]:
    snap = _identity_snapshot()
    if snap is None:
        return "local", []
    return (
        str(snap.get("user") or snap.get("role") or "unknown"),
        [str(value) for value in snap.get("scope") or []],
    )


def _refresh_identity_for_run(snapshot: dict | None) -> dict | None:
    """后台执行前复核权限：实时查询用户表，被禁用/撤权立即拒绝。"""
    if snapshot is None:
        return None
    live = dict(snapshot)
    user_id = int(snapshot.get("user_id") or 0)
    if user_id:
        try:
            import user_auth
            fresh = user_auth.get_user(user_id)
        except Exception:
            fresh = None
        if fresh is not None:
            if fresh.get("disabled") or str(fresh.get("username") or "") != str(snapshot.get("user") or ""):
                raise PermissionError("任务提交者的账号已被禁用，拒绝后台执行")
            role = str(fresh.get("role") or snapshot.get("role") or "")
            live["role"] = role
            live["permissions"] = list(runtime_config.ROLE_PERMISSIONS.get(role, []))
            live["scope"] = list(fresh.get("scope") or [])
            live["scope_mode"] = "all" if role == "admin" else "list"
    return live


def submit(kind: str, params: dict[str, Any] | None = None) -> dict:
    if kind not in _runner_registry:
        raise ValueError(f"未知任务类型：{kind}")
    owner, scope = _identity_meta()
    task_id = uuid.uuid4().hex
    body = dict(params or {})
    body["__identity__"] = _identity_snapshot()
    with get_conn() as c:
        c.execute("""INSERT INTO async_task_jobs
            (id,kind,owner,scope_json,params_json) VALUES (?,?,?,?,?)""", (
            task_id, kind, owner, json.dumps(scope, ensure_ascii=False),
            json.dumps(body, ensure_ascii=False),
        ))
    if os.environ.get("FLOWOPS_DISABLE_BACKGROUND", "0").lower() not in {"1", "true", "yes", "on"}:
        start_runtime()
        _queue.put(task_id)
    return public_task(task_id) or {"id": task_id, "status": "pending", "progress": 0}


def _row(task_id: str) -> dict | None:
    with get_conn() as c:
        row = c.execute("SELECT * FROM async_task_jobs WHERE id=?", (str(task_id),)).fetchone()
    return dict(row) if row else None


def public_task(task_id: str) -> dict | None:
    row = _row(task_id)
    if row is None:
        return None
    result = None
    if row.get("result_json"):
        try:
            result = json.loads(row["result_json"])
        except (TypeError, ValueError):
            result = row["result_json"]
    return {
        "id": row["id"],
        "kind": row["kind"],
        "status": row["status"],
        "progress": int(row.get("progress") or 0),
        "result": result,
        "error": row.get("error") or "",
        "cancelRequested": bool(row.get("cancel_requested")),
        "attempts": int(row.get("attempts") or 0),
        "createdAt": row.get("created_at"),
        "startedAt": row.get("started_at"),
        "finishedAt": row.get("finished_at"),
    }


def can_access(task: dict) -> bool:
    identity = access_scope.current_identity()
    if identity is None:
        return True
    if str(identity.get("role") or "") == "admin":
        return True
    owner, _scope = _identity_meta()
    return str(task.get("owner") or "") == owner


def _lease_seconds() -> float:
    try:
        return max(15.0, float(os.environ.get("FLOWOPS_TASK_LEASE_SECONDS", "300") or 300))
    except ValueError:
        return 300.0


def _claim(task_id: str) -> dict | None:
    import time as _time
    token = uuid.uuid4().hex
    now_ts = _time.time()
    with get_conn() as c:
        cur = c.execute(
            "UPDATE async_task_jobs SET status='running', attempts=attempts+1, "
            "started_at=COALESCE(started_at,CURRENT_TIMESTAMP), error='', "
            "lease_token=?, lease_until=? WHERE id=? AND status='pending'",
            (token, now_ts + _lease_seconds(), str(task_id)),
        )
        if not int(cur.rowcount or 0):
            return None
        row = c.execute("SELECT * FROM async_task_jobs WHERE id=?", (str(task_id),)).fetchone()
    return dict(row) if row else None


def _touch_lease(task_id: str, token: str) -> bool:
    import time as _time
    with get_conn() as c:
        cur = c.execute(
            "UPDATE async_task_jobs SET lease_until=? WHERE id=? AND status='running' AND lease_token=?",
            (_time.time() + _lease_seconds(), str(task_id), str(token)),
        )
        return bool(int(cur.rowcount or 0))


def _progress(task_id: str, value: int, message: str = "", lease_token: str | None = None) -> None:
    import time as _time
    clamped = max(0, min(int(value), 99))
    with get_conn() as c:
        if lease_token is not None:
            c.execute(
                "UPDATE async_task_jobs SET progress=?, error=?, lease_until=? "
                "WHERE id=? AND status='running' AND lease_token=?",
                (clamped, str(message or "")[:500], _time.time() + _lease_seconds(), str(task_id), lease_token),
            )
        else:
            c.execute(
                "UPDATE async_task_jobs SET progress=?, error=? WHERE id=? AND status='running'",
                (clamped, str(message or "")[:500], str(task_id)),
            )


def _is_cancelled(task_id: str, lease_token: str | None = None) -> bool:
    with get_conn() as c:
        row = c.execute(
            "SELECT cancel_requested,status,lease_token FROM async_task_jobs WHERE id=?",
            (str(task_id),),
        ).fetchone()
    if not row:
        return True
    if lease_token is not None:
        return (
            bool(row["cancel_requested"])
            or row["status"] != "running"
            or str(row["lease_token"]) != str(lease_token)
        )
    return bool(row["cancel_requested"])


def _cas(task_id: str, token: str, sql_tail: str, params: tuple = ()) -> bool:
    with get_conn() as c:
        cur = c.execute(
            f"UPDATE async_task_jobs SET {sql_tail} WHERE id=? AND status='running' AND lease_token=?",
            (*params, str(task_id), str(token)),
        )
        return bool(int(cur.rowcount or 0))


def _worker_app_context():
    try:
        from flask import current_app, has_app_context
        if has_app_context():
            return current_app.app_context()
    except Exception:
        pass
    import sys as _s
    mod = _s.modules.get('sau_backend')
    if mod is not None and getattr(mod, 'app', None) is not None:
        return mod.app.app_context()
    from flask import Flask
    return Flask('task_jobs_worker').app_context()


def _run(task_id: str) -> None:
    task = _claim(task_id)
    if task is None:
        return
    token = str(task.get("lease_token") or "")
    kind = str(task.get("kind") or "")
    fn = _runner_registry.get(kind)
    if fn is None:
        if _cas(task_id, token, "status='failed',error=?,finished_at=CURRENT_TIMESTAMP,lease_token='',lease_until=0",
                (f"任务执行器不存在：{kind}",)):
            _notify_terminal(task, "failed", f"任务执行器不存在：{kind}")
        return

    stop_hb = threading.Event()

    def _hb():
        while not stop_hb.wait(min(15.0, max(1.0, _lease_seconds() / 4))):
            if not _touch_lease(task_id, token):
                return

    threading.Thread(target=_hb, name=f"task-lease-hb-{task_id[:8]}", daemon=True).start()
    try:
        raw_params = json.loads(task.get("params_json") or "{}")
        snapshot = raw_params.pop("__identity__", None) if isinstance(raw_params, dict) else None
        identity = _refresh_identity_for_run(snapshot)
        if kind in ("dm.reply", "dm.media", "dm.ai_draft") and identity is not None:
            if not runtime_config.has_permission(identity, runtime_config.PERM_MESSAGE_OPERATE):
                raise PermissionError("提交者已不具备 message.operate 权限，已阻止后台私信操作")
        with _worker_app_context(), access_scope.use_identity(identity):
            result = fn(
                dict(raw_params),
                lambda value, message="": _progress(task_id, value, message, token),
                lambda: _is_cancelled(task_id, token),
            )
        changed = _cas(
            task_id, token,
            "status='success',progress=100,result_json=?,error='',finished_at=CURRENT_TIMESTAMP,lease_token='',lease_until=0",
            (json.dumps(result, ensure_ascii=False),),
        )
        if changed:
            with _lock:
                status["processed"] += 1
            _notify_terminal(task, "success")
    except TaskCancelled:
        if _cas(task_id, token, "status='cancelled',error='用户取消',finished_at=CURRENT_TIMESTAMP,lease_token='',lease_until=0"):
            _notify_terminal(task, "cancelled", "用户取消")
    except PermissionError as exc:
        if _cas(task_id, token, "status='failed',error=?,finished_at=CURRENT_TIMESTAMP,lease_token='',lease_until=0",
                (str(exc)[:1000],)):
            _notify_terminal(task, "failed", str(exc)[:1000])
    except Exception as exc:
        traceback.print_exc()
        attempts = int(task.get("attempts") or 1)
        # 私信发送一旦异常，可能已在平台发出：绝不盲目自动重发，转人工确认。
        if kind in ("dm.reply", "dm.media"):
            if _cas(
                task_id, token,
                "status='uncertain',error=?,finished_at=CURRENT_TIMESTAMP,lease_token='',lease_until=0",
                (f"发送结果未知（{str(exc)[:200]}），为避免重复发送请人工确认",),
            ):
                _notify_terminal(task, "uncertain", str(exc)[:300])
            return
        if attempts < MAX_ATTEMPTS and not _is_cancelled(task_id, token):
            with get_conn() as c:
                c.execute(
                    "UPDATE async_task_jobs SET status='pending',error=?,started_at=NULL,"
                    "lease_token='',lease_until=0 WHERE id=? AND status='running' AND lease_token=?",
                    (str(exc)[:500], str(task_id), token),
                )
            _queue.put(task_id)
        else:
            if _cas(task_id, token, "status='failed',error=?,finished_at=CURRENT_TIMESTAMP,lease_token='',lease_until=0",
                    (str(exc)[:1000],)):
                with _lock:
                    status["failed"] += 1
                _notify_terminal(task, "failed", str(exc)[:1000])
    finally:
        stop_hb.set()


def reap_stale(limit: int = 200) -> int:
    """回收租约已过期的 running 短任务；私信类转 uncertain 不标失败，防止已发出消息被误报。"""
    import time as _time
    if TASK_STALE_SECONDS <= 0:
        return 0
    now_ts = _time.time()
    kinds = sorted(_SHORT_RUNNING_KINDS)
    marks = ",".join("?" for _ in kinds)
    reaped_failed = 0
    total = 0
    with get_conn() as c:
        rows = c.execute(
            f"SELECT * FROM async_task_jobs WHERE status='running' AND kind IN ({marks}) "
            "AND COALESCE(lease_until,0) < ? ORDER BY lease_until LIMIT ?",
            (*kinds, now_ts, int(limit)),
        ).fetchall()
        for row in rows:
            task = dict(row)
            token = str(task.get("lease_token") or "")
            reason = f"任务租约已过期（超过 {int(TASK_STALE_SECONDS)}s 未完成）"
            if str(task.get("kind") or "") in {"dm.reply", "dm.media"}:
                cur = c.execute(
                    "UPDATE async_task_jobs SET status='uncertain',error=?,finished_at=CURRENT_TIMESTAMP,"
                    "lease_token='',lease_until=0 WHERE id=? AND status='running' AND lease_token=?",
                    (f"{reason}，消息可能已发出，请人工确认", task["id"], token),
                )
                if int(cur.rowcount or 0):
                    _notify_terminal(task, "uncertain", reason)
                    total += 1
            else:
                cur = c.execute(
                    "UPDATE async_task_jobs SET status='failed',error=?,finished_at=CURRENT_TIMESTAMP,"
                    "lease_token='',lease_until=0 WHERE id=? AND status='running' AND lease_token=?",
                    (reason[:1000], task["id"], token),
                )
                if int(cur.rowcount or 0):
                    reaped_failed += 1
                    total += 1
    if reaped_failed:
        with _lock:
            status["failed"] += reaped_failed
    return total


def _finish_failed(task_id: str, error: str) -> None:
    with get_conn() as c:
        cur = c.execute(
            "UPDATE async_task_jobs SET status='failed',error=?,finished_at=CURRENT_TIMESTAMP,"
            "lease_token='',lease_until=0 WHERE id=? AND status IN ('pending','running')",
            (str(error)[:1000], str(task_id)),
        )
        if int(cur.rowcount or 0):
            with _lock:
                status["failed"] += 1


def _worker(worker_index: int | str = 0) -> None:
    beat_name = f"async-task-runner-{worker_index}"
    runtime_guard.register(
        beat_name, description=f"异步任务 worker {worker_index}",
        interval=30, launcher=lambda: _restart_worker(worker_index),
    )
    while True:
        try:
            task_id = _queue.get(timeout=15)
        except queue.Empty:
            try:
                reap_stale()
            except Exception:
                traceback.print_exc()
            runtime_guard.beat(beat_name)
            continue
        with _lock:
            status["queueSize"] = _queue.qsize()
        try:
            _run(task_id)
        except Exception:
            traceback.print_exc()
        finally:
            _queue.task_done()
            runtime_guard.beat(beat_name)


def _recover_interrupted() -> int:
    """只回收租约已过期的 running 任务；其他进程持有的有效租约绝不抢跑。"""
    import time as _time
    now_ts = _time.time()
    changed_count = 0
    with get_conn() as c:
        rows = c.execute(
            "SELECT id,kind,attempts FROM async_task_jobs WHERE status='running' AND COALESCE(lease_until,0) < ?",
            (now_ts,),
        ).fetchall()
        for row in rows:
            if str(row["kind"] or "") in {"dm.reply", "dm.media"}:
                cur = c.execute(
                    "UPDATE async_task_jobs SET status='uncertain',"
                    "error='进程重启且租约过期，发送结果未知，请人工确认后处理',finished_at=CURRENT_TIMESTAMP,"
                    "lease_token='',lease_until=0 WHERE id=? AND status='running' AND COALESCE(lease_until,0)<?",
                    (row["id"], now_ts),
                )
                changed_count += int(cur.rowcount or 0)
            elif int(row["attempts"] or 0) >= MAX_ATTEMPTS:
                cur = c.execute(
                    "UPDATE async_task_jobs SET status='failed',"
                    "error='进程重启且重试次数已用尽',finished_at=CURRENT_TIMESTAMP,lease_token='',lease_until=0 "
                    "WHERE id=? AND status='running' AND COALESCE(lease_until,0)<?",
                    (row["id"], now_ts),
                )
                changed_count += int(cur.rowcount or 0)
            else:
                cur = c.execute(
                    "UPDATE async_task_jobs SET status='pending',started_at=NULL,"
                    "lease_token='',lease_until=0,"
                    "error='进程重启且租约已过期，等待恢复' WHERE id=? AND status='running' AND COALESCE(lease_until,0)<?",
                    (row["id"], now_ts),
                )
                changed_count += int(cur.rowcount or 0)
        c.execute(
            "DELETE FROM async_task_jobs WHERE status IN ('success','failed','cancelled') "
            "AND created_at<datetime('now', ?)",
            (f"-{TASK_RETENTION_DAYS} days",),
        )
    return changed_count


def start_runtime() -> bool:
    global _workers_started
    with _lock:
        if _workers_started:
            return False
        _workers_started = True
        status["started"] = True
    _recover_interrupted()
    try:
        reap_stale()
    except Exception:
        traceback.print_exc()
    with get_conn() as c:
        pending = [row[0] for row in c.execute(
            "SELECT id FROM async_task_jobs WHERE status='pending' ORDER BY created_at"
        ).fetchall()]
    for task_id in pending:
        _queue.put(task_id)
    for index in range(4):
        threading.Thread(target=_worker, args=(index,), name=f"async-task-worker-{index}", daemon=True).start()
    return True


def _restart_worker(worker_index: int | str = "restarted"):
    thread = threading.Thread(
        target=_worker, args=(worker_index,),
        name=f"async-task-worker-{worker_index}-restarted", daemon=True,
    )
    thread.start()
    return thread


def cancel(task_id: str) -> bool:
    task = _row(task_id)
    if not task or task.get("status") in {"success", "failed", "cancelled", "uncertain"}:
        return False
    with get_conn() as c:
        if task.get("status") == "pending":
            cur = c.execute(
                "UPDATE async_task_jobs SET status='cancelled',"
                "cancel_requested=1,error='用户取消',finished_at=CURRENT_TIMESTAMP,"
                "lease_token='',lease_until=0 WHERE id=? AND status='pending'",
                (str(task_id),),
            )
        else:
            cur = c.execute("UPDATE async_task_jobs SET cancel_requested=1 WHERE id=?", (str(task_id),))
    return bool(cur.rowcount)


bp = Blueprint("task_jobs", __name__)


@bp.route("/api/v2/tasks/<task_id>", methods=["GET"])
def task_status(task_id: str):
    task = public_task(task_id)
    raw = _row(task_id)
    if task is None or raw is None:
        return jsonify({"code": 404, "msg": "任务不存在", "data": None}), 404
    if not can_access(raw):
        return access_scope.forbidden("无权访问该任务")
    return jsonify({"code": 200, "msg": None, "data": task}), 200


@bp.route("/api/v2/tasks/<task_id>/cancel", methods=["POST"])
def task_cancel(task_id: str):
    raw = _row(task_id)
    if raw is None:
        return jsonify({"code": 404, "msg": "任务不存在", "data": None}), 404
    if not can_access(raw):
        return access_scope.forbidden("无权访问该任务")
    return jsonify({"code": 200, "msg": None, "data": {"cancelled": cancel(task_id)}}), 200


@bp.route("/api/v2/tasks", methods=["GET"])
def task_list():
    limit = max(1, min(int(request.args.get("limit", 50)), 200))
    owner, _scope = _identity_meta()
    with get_conn() as c:
        identity = access_scope.current_identity()
        if owner == "local" or (identity and identity.get("role") == "admin"):
            rows = c.execute(
                "SELECT id FROM async_task_jobs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT id FROM async_task_jobs WHERE owner=? ORDER BY created_at DESC LIMIT ?",
                (owner, limit),
            ).fetchall()
    return jsonify({"code": 200, "msg": None,
                    "data": [public_task(row[0]) for row in rows]}), 200


def stats() -> dict:
    with _lock:
        return dict(status)
