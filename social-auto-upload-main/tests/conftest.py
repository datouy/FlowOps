# -*- coding: utf-8 -*-
"""全局测试隔离：在任何测试模块 import 业务代码之前完成路径隔离。"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_SESSION_TMP = Path(tempfile.mkdtemp(prefix='flowops-pytest-base-'))
for _sub in ('db', 'cookiesFile', 'cookies', 'videoFile', 'uploadFile', 'dm_media'):
    (_SESSION_TMP / _sub).mkdir(parents=True, exist_ok=True)

os.environ['FLOWOPS_TEST_SESSION_DIR'] = str(_SESSION_TMP)
os.environ['FLOWOPS_DISABLE_BACKGROUND'] = '1'
os.environ.setdefault('FLOWOPS_SHARED_BROWSER', '0')
os.environ.setdefault('FLOWOPS_ACCOUNT_MIN_INTERVAL', '0')
os.environ.setdefault('FLOWOPS_ACCOUNT_JITTER', '0')
os.environ['FLOWOPS_ACCOUNT_LEASE_DB'] = str(_SESSION_TMP / 'db' / 'account_leases.db')
os.environ['FLOWOPS_EVENT_BUS_DB'] = str(_SESSION_TMP / 'db' / 'event_bus.db')

import conf  # noqa: E402

conf.BASE_DIR = _SESSION_TMP

_REAL_DB_ROOT = (ROOT / 'db').resolve()
_REAL_ROOT_DB = (ROOT / 'database.db').resolve()
_orig_sqlite_connect = sqlite3.connect


def _redirect_db_target(database):
    if os.environ.get('FLOWOPS_ALLOW_REAL_DB_IN_TESTS') == '1':
        return database
    if not isinstance(database, (str, os.PathLike)):
        return database
    raw = str(database)
    if raw.startswith('file:') or raw == ':memory:':
        return database
    try:
        resolved = Path(raw).expanduser().resolve()
    except OSError:
        return database
    in_real_db = resolved.parent == _REAL_DB_ROOT and resolved.suffix == '.db'
    if in_real_db or resolved == _REAL_ROOT_DB:
        return _SESSION_TMP / 'db' / resolved.name
    return database


def _guarded_sqlite_connect(database, *args, **kwargs):
    target = _redirect_db_target(database)
    if isinstance(target, Path):
        target.parent.mkdir(parents=True, exist_ok=True)
    return _orig_sqlite_connect(target, *args, **kwargs)


sqlite3.connect = _guarded_sqlite_connect

import db_utils  # noqa: E402

db_utils.sqlite3.connect = _guarded_sqlite_connect

# 预导入会在 import 时建表的模块，让它们绑定到临时 DB 常量。
for _mod_name in (
    'publish_jobs', 'job_events', 'ai_pack_jobs', 'ai_usage', 'task_jobs',
    'dm_ops', 'daily_metrics', 'material_ops', 'material_hub', 'ai_content',
):
    try:
        __import__(_mod_name)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _isolated_publish_preflight(monkeypatch):
    """Keep legacy scheduler fixtures isolated from real credential files."""
    monkeypatch.setenv('FLOWOPS_PUBLISH_PREFLIGHT', '0')
    monkeypatch.setenv('FLOWOPS_ACCOUNT_MIN_INTERVAL', '0')
    monkeypatch.setenv('FLOWOPS_ACCOUNT_JITTER', '0')
    monkeypatch.setenv('FLOWOPS_DM_ACCOUNTS_PER_TICK', '0')
    monkeypatch.setenv('FLOWOPS_ACCOUNT_LEASE_DB', str(_SESSION_TMP / 'db' / 'account_leases.db'))
    monkeypatch.setenv('FLOWOPS_EVENT_BUS_DB', str(_SESSION_TMP / 'db' / 'event_bus.db'))
