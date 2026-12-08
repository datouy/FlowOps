# -*- coding: utf-8 -*-
"""会话保活：判定口径、账本、调度与补种逻辑的单测（不启动浏览器）。"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import pytest

import session_keeper
import session_ledger
import session_probe
from utils.account_environment import missing_cookies


# --------------------------------------------------------------- 判定口径

REAL_SID_GUARD = "7f5a1c%7C1795158142%7C5184000%7CTue,+19-Jan-2027+07:02:22+GMT"


def test_parse_sid_guard_reads_the_60_day_window():
    parsed = session_ledger.parse_sid_guard(REAL_SID_GUARD)
    assert parsed is not None
    assert parsed["validSeconds"] == 5184000
    assert parsed["validDays"] == 60.0
    issued = datetime.strptime(parsed["issuedAt"], "%Y-%m-%d %H:%M:%S")
    expires = datetime.strptime(parsed["expiresAt"], "%Y-%m-%d %H:%M:%S")
    assert (expires - issued) == timedelta(days=60)


@pytest.mark.parametrize("value", ["", "abc", "only|2", "x|not-a-number|5184000", "x|1795158142|0"])
def test_parse_sid_guard_never_raises_on_garbage(value):
    assert session_ledger.parse_sid_guard(value) is None


def test_window_from_cookies_prefers_sid_guard_then_falls_back():
    window = session_probe.window_from_cookies([
        {"name": "sid_guard", "domain": ".douyin.com", "value": REAL_SID_GUARD},
        {"name": "sessionid", "domain": ".douyin.com", "value": "v", "expires": 1},
    ])
    assert window["source"] == "sid_guard"
    assert window["validDays"] == 60.0

    fallback = session_probe.window_from_cookies([
        {"name": "web_session", "domain": ".xiaohongshu.com", "value": "v",
         "expires": (datetime.now() + timedelta(days=9)).timestamp()},
    ])
    assert fallback["source"] == "cookie_expiry"
    assert fallback["expiresAt"]


def test_detect_walls_separates_login_from_risk():
    assert session_probe.detect_walls("请扫码登录")[0] is True
    # "验证码登录"是登录页的正常文案，不能当成风控
    login, risk = session_probe.detect_walls("验证码登录 / 密码登录")
    assert login is True and risk is False
    login, risk = session_probe.detect_walls("请完成安全验证后重试")
    assert risk is True
    assert session_probe.detect_walls("") == (False, False)


def test_classify_keeps_risk_and_network_out_of_expired():
    assert session_probe.classify([], [], login_wall=True) == "expired"
    assert session_probe.classify([], [], risk_wall=True) == "risk"
    assert session_probe.classify([], [], error_kind="timeout") == "network"
    assert session_probe.classify([{"cookie": "sessionid@.douyin.com", "change": "rotated"}],
                                  []) == "renewed"
    assert session_probe.classify([], [{"cookie": "ttwid@.douyin.com", "change": "rotated"}]) \
        == "device_refreshed"
    assert session_probe.classify([], []) == "unchanged"


def test_diff_cookies_reports_rotation_disappearance_and_new():
    before = session_probe.cookie_signature([
        {"name": "sessionid", "domain": ".douyin.com", "value": "old"},
        {"name": "ttwid", "domain": ".douyin.com", "value": "t1"},
        {"name": "gone", "domain": ".douyin.com", "value": "x"},
    ])
    after = session_probe.cookie_signature([
        {"name": "sessionid", "domain": ".douyin.com", "value": "old"},
        {"name": "ttwid", "domain": ".douyin.com", "value": "t2"},
        {"name": "s_v_web_id", "domain": ".douyin.com", "value": "new"},
    ])
    changes = session_probe.diff_cookies(before, after, ("sessionid", "ttwid", "s_v_web_id", "gone"))
    by_cookie = {item["cookie"]: item["change"] for item in changes}
    assert by_cookie["ttwid@.douyin.com"] == "rotated"
    assert by_cookie["s_v_web_id@.douyin.com"] == "appeared"
    assert by_cookie["gone@.douyin.com"] == "disappeared"
    assert "sessionid@.douyin.com" not in by_cookie


# --------------------------------------------------------------- 账本

def _tmp_base(tmp_path: Path) -> Path:
    (tmp_path / "db").mkdir(parents=True, exist_ok=True)
    return tmp_path


def test_ledger_records_window_and_hides_warning_from_last_touch(tmp_path):
    base = _tmp_base(tmp_path)
    session_ledger.record(
        7, 3, "device_refreshed", source="keeper",
        session_issued_at="2026-11-20 15:02:22",
        session_expires_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        session_rotated=False, cookie_total=52, cookie_changed=3, base_dir=base,
    )
    state = session_ledger.state_for(7, base_dir=base)
    assert state["outcome"] == "device_refreshed"
    assert state["daysLeft"] == 0.0
    assert state["deviceRefreshed30d"] == 1

    session_ledger.record(7, 3, "window_warning", source="keeper", error="剩余 0 天", base_dir=base)
    assert session_ledger.warned_recently(7, base_dir=base) is True
    # 预警事件不能覆盖"上次触达"的语义
    assert session_ledger.latest(7, base_dir=base)["outcome"] == "device_refreshed"


def test_ledger_window_days_left_uses_session_expiry(tmp_path):
    base = _tmp_base(tmp_path)
    expires = datetime.now() + timedelta(days=12)
    session_ledger.record(9, 3, "unchanged",
                          session_expires_at=expires.strftime("%Y-%m-%d %H:%M:%S"),
                          base_dir=base)
    left = session_ledger.window_days_left(9, base_dir=base)
    assert left is not None and 11.9 <= left <= 12.1


def test_window_days_left_survives_rows_without_window(tmp_path):
    """``checked_only``/``deferred`` 这类没有窗口证据的触达不能把剩余天数清空。"""
    base = _tmp_base(tmp_path)
    expires = datetime.now() + timedelta(days=40)
    session_ledger.record(11, 3, "device_refreshed",
                          session_expires_at=expires.strftime("%Y-%m-%d %H:%M:%S"),
                          base_dir=base)
    session_ledger.record(11, 3, "deferred", base_dir=base, error="常驻通道在跑")
    session_ledger.record(11, 3, "checked_only", base_dir=base)

    state = session_ledger.state_for(11, base_dir=base)
    assert state["outcome"] == "checked_only"
    assert state["daysLeft"] is not None and 39.5 <= state["daysLeft"] <= 40.1
    assert state["sessionExpiresAt"]


def test_ledger_unknown_outcome_is_normalised(tmp_path):
    base = _tmp_base(tmp_path)
    session_ledger.record(1, 3, "totally-bogus", base_dir=base)
    assert session_ledger.latest(1, base_dir=base)["outcome"] == "unchanged"


# --------------------------------------------------------------- 调度

def test_next_due_respects_platform_base_hours(monkeypatch):
    monkeypatch.setenv("FLOWOPS_KEEPER_JITTER", "0")
    now = datetime(2026, 11, 27, 10, 0, 0)
    last = now - timedelta(hours=10)
    due = session_keeper.next_due_at(3, 43, last, now=now)
    assert due == last + timedelta(hours=36)
    assert due > now  # 抖音 36h 基线，10 小时前触达过就不该再触达


def test_env_override_beats_platform_default(monkeypatch):
    monkeypatch.setenv("FLOWOPS_KEEPER_HOURS_DOUYIN", "12")
    assert session_keeper.base_hours(3) == 12.0


def test_active_window_parsing(monkeypatch):
    monkeypatch.setenv("FLOWOPS_KEEPER_ACTIVE_HOURS", "9-22")
    assert session_keeper.active_window() == (9, 22)
    assert session_keeper.in_active_window(datetime(2026, 11, 27, 12, 0)) is True
    assert session_keeper.in_active_window(datetime(2026, 11, 27, 3, 0)) is False
    monkeypatch.setenv("FLOWOPS_KEEPER_ACTIVE_HOURS", "bad")
    assert session_keeper.active_window() == (8, 23)


def test_jitter_is_stable_per_account_and_bounded(monkeypatch):
    monkeypatch.setenv("FLOWOPS_KEEPER_JITTER", "0.3")
    first = session_keeper._stable_jitter(3, 43)
    assert first == session_keeper._stable_jitter(3, 43)
    assert -0.3 <= first <= 0.3


# --------------------------------------------------------------- cookie 补种

def test_missing_cookies_only_fills_gaps_and_skips_expired():
    state = {"cookies": [
        {"name": "sessionid", "domain": ".douyin.com", "path": "/", "value": "a", "expires": -1},
        {"name": "csrf_session_id", "domain": "creator.douyin.com", "path": "/",
         "value": "b", "expires": -1},
        {"name": "stale", "domain": ".douyin.com", "path": "/", "value": "c",
         "expires": datetime(2020, 1, 1).timestamp()},
    ]}
    existing = [
        {"name": "sessionid", "domain": ".douyin.com", "path": "/"},
        {"name": "ttwid", "domain": ".douyin.com", "path": "/"},
    ]
    filled = missing_cookies(state, existing)
    names = sorted(item["name"] for item in filled)
    assert names == ["csrf_session_id"]


def test_missing_cookies_tolerates_bad_state():
    assert missing_cookies({}, []) == []
    assert missing_cookies({"cookies": [None, "x", 1]}, []) == []


# --------------------------------------------------------------- 关浏览器（D8）

def test_close_sync_resource_runs_in_calling_thread():
    """同步 Playwright 的 close() 绑定 greenlet，换线程必失败（历史缺陷 D8）。"""
    import threading

    from utils import browser_timeout

    calls: dict[str, object] = {}

    class SyncContext:
        def close(self):
            calls["thread"] = threading.get_ident()
            calls["closed"] = True

    ok = browser_timeout.close_async_resource(SyncContext(), timeout=5, label="测试关闭")
    assert ok is True
    assert calls.get("closed") is True
    assert calls.get("thread") == threading.get_ident()


def test_close_sync_resource_swallows_close_failure():
    from utils import browser_timeout

    class Broken:
        def close(self):
            raise RuntimeError("boom")

    assert browser_timeout.close_async_resource(Broken(), timeout=5, label="测试关闭") is False


# --------------------------------------------------------------- 账号租约

def _lease_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWOPS_ACCOUNT_LEASE_DB", str(tmp_path / "leases.db"))
    monkeypatch.setenv("FLOWOPS_ACCOUNT_MIN_INTERVAL", "0")
    monkeypatch.setenv("FLOWOPS_ACCOUNT_JITTER", "0")
    import utils.account_serial as serial

    serial.reset_for_tests()
    return tmp_path / "leases.db"


def test_account_lease_is_reentrant_in_one_thread(tmp_path, monkeypatch):
    db = _lease_env(tmp_path, monkeypatch)
    from utils.account_serial import account_lease

    with account_lease("account:3:daily") as outer:
        assert outer["reentrant"] is False
        # 同线程重复获取（私信函数 → 客户端内部）不能自锁
        with account_lease("account:3:daily") as inner:
            assert inner["reentrant"] is True
    # 释放后可以再次获取
    with account_lease("account:3:daily") as again:
        assert again["reentrant"] is False
    assert db.exists()
    with sqlite3.connect(str(db)) as conn:
        assert conn.execute(
            "SELECT lease_until FROM account_leases WHERE account_key='account:3:daily'"
        ).fetchone()[0] == 0


def test_async_lease_acquires_and_releases(tmp_path, monkeypatch):
    import asyncio

    db = _lease_env(tmp_path, monkeypatch)
    from utils.account_serial import account_lease_async

    async def scenario():
        async with account_lease_async("account:1:xhs") as info:
            assert info["account"] == "account:1:xhs"

    asyncio.run(scenario())
    with sqlite3.connect(str(db)) as conn:
        row = conn.execute(
            "SELECT lease_until FROM account_leases WHERE account_key='account:1:xhs'"
        ).fetchone()
    assert row is not None and float(row[0]) == 0


def test_database_lease_blocks_second_holder(tmp_path, monkeypatch):
    _lease_env(tmp_path, monkeypatch)
    from utils.account_serial import DatabaseLease

    first = DatabaseLease("account:2:tencent", timeout=5)
    first.acquire()
    try:
        with pytest.raises(RuntimeError):
            DatabaseLease("account:2:tencent", timeout=0.5).acquire()
    finally:
        first.release()
    # 主租约释放后第二个持有者可以拿到
    second = DatabaseLease("account:2:tencent", timeout=2)
    second.acquire()
    second.release()


def test_lease_key_matches_publish_namespace():
    from utils.account_serial import account_key, lease_key

    account = {"id": 43, "type": 3, "userName": "龙脊抖音", "filePath": "872a.enc"}
    assert lease_key(account) == account_key(3, "龙脊抖音", 43, "872a.enc")
    assert lease_key(None) == account_key(None, None, None, None)


# --------------------------------------------------------------- 保活触达

def test_touch_account_defers_when_warm_session_exists(tmp_path, monkeypatch):
    """抖音私信常驻标签页在跑时，保活不再开第二个浏览器。"""
    import asyncio
    from functools import partial

    base = _tmp_base(tmp_path)
    monkeypatch.setattr(
        session_keeper.session_ledger, "record",
        partial(session_ledger.record, base_dir=base),
    )
    monkeypatch.setattr(
        session_keeper.session_ledger, "window_days_left",
        partial(session_ledger.window_days_left, base_dir=base),
    )
    monkeypatch.setattr(
        session_keeper.session_ledger, "warned_recently",
        partial(session_ledger.warned_recently, base_dir=base),
    )
    monkeypatch.setattr(session_keeper, "_has_warm_session", lambda account_id: True)

    account = {"id": 43, "type": 3, "userName": "龙脊抖音", "filePath": "a.enc"}
    result = asyncio.run(session_keeper.touch_account(account))
    assert result["outcome"] == "deferred"
    assert "常驻" in result["error"]
    assert session_ledger.latest(43, base_dir=base)["outcome"] == "deferred"


def test_touch_account_reports_expired_without_killing_twice(tmp_path, monkeypatch):
    """探针只能说 expired，健康度累计由 account_store 负责（这里只验账本口径）。"""
    import asyncio
    from functools import partial

    base = _tmp_base(tmp_path)
    monkeypatch.setattr(
        session_ledger, "record",
        partial(session_ledger.record, base_dir=base),
    )

    async def fake_probe(account):
        return {"outcome": "expired", "window": {}, "error": "出现扫码登录", "alive": False}

    account = {"id": 44, "type": 3, "userName": "测试号", "filePath": "b.enc"}
    monkeypatch.setattr(session_keeper, "_cookie_path", lambda item: tmp_path / "b.enc")
    monkeypatch.setattr(session_keeper, "_apply_health", lambda item, payload: None)
    monkeypatch.setattr(session_keeper, "_maybe_warn", lambda item, payload: None)
    result = asyncio.run(session_keeper.touch_account(account, probe=fake_probe))
    assert result["outcome"] == "expired"
    assert session_ledger.latest(44, base_dir=base)["outcome"] == "expired"


# --------------------------------------------------------------- 健康度回写
def test_mark_probe_only_treats_expired_as_failure(tmp_path, monkeypatch):
    import account_store

    base = _tmp_base(tmp_path)
    store = account_store.get_store(base)
    store.ensure_schema()
    with sqlite3.connect(str(base / "db" / "database.db")) as conn:
        conn.execute(
            "INSERT INTO user_info (type,filePath,userName,status) VALUES (3,'a.enc','小号',1)"
        )
        conn.commit()
        account_id = conn.execute("SELECT id FROM user_info").fetchone()[0]

    # 网络失败 / 风控：不推状态，只留原因
    store.mark_probe(account_id, "network", "页面加载超时")
    assert store.get(account_id)["status"] == 1
    store.mark_probe(account_id, "risk", "命中安全验证")
    assert store.get(account_id)["status"] == 1

    # 真失效：累计到阈值才置异常（默认 2 次）
    store.mark_probe(account_id, "expired", "出现扫码登录")
    assert store.get(account_id)["status"] == 1
    store.mark_probe(account_id, "expired", "出现扫码登录")
    assert store.get(account_id)["status"] == 0

    # 一次成功触达立刻恢复
    store.mark_probe(account_id, "device_refreshed")
    assert store.get(account_id)["status"] == 1


def test_mark_probe_deferred_keeps_previous_state(tmp_path):
    """有常驻通道时只落账本，不碰健康度（不能把"没触达"当成"失败"）。"""
    import account_store

    base = _tmp_base(tmp_path)
    store = account_store.get_store(base)
    store.ensure_schema()
    with sqlite3.connect(str(base / "db" / "database.db")) as conn:
        conn.execute(
            "INSERT INTO user_info (type,filePath,userName,status) VALUES (3,'a.enc','小号',1)"
        )
        conn.commit()
        account_id = conn.execute("SELECT id FROM user_info").fetchone()[0]

    store.mark_probe(account_id, "expired", "出现扫码登录")   # streak=1，尚未判死
    before = store.get(account_id)
    store.mark_probe(account_id, "deferred", "常驻标签页在跑")
    row = store.get(account_id)
    assert row["status"] == 1
    assert row["failStreak"] == 1  # deferred 没有清零，也没有累加
    assert row["failReason"] == before["failReason"]  # 连原因都没被覆盖
