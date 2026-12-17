from __future__ import annotations

from datetime import datetime, timedelta

import daily_metrics


def _day(days_ago: int) -> str:
    return (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d")


def _row(day: str, platform: int, account: str, plays: int) -> dict:
    return {
        "stat_date": day,
        "platform": platform,
        "account": account,
        "contents": 0,
        "plays": plays,
        "likes": 0,
        "comments": 0,
        "collects": 0,
        "shares": 0,
        "followers": 0,
    }


def test_series_uses_baseline_before_window_and_per_account_snapshots(monkeypatch):
    start = _day(2)
    baseline = _day(3)
    middle = _day(1)
    today = _day(0)

    rows = [
        _row(start, 3, "甲", 130),
        _row(start, 3, "乙", 80),
        _row(middle, 3, "甲", 160),
        _row(today, 3, "甲", 200),
        _row(today, 3, "乙", 90),
        _row(today, 3, "丙", 100),
    ]
    baseline_rows = [
        _row(baseline, 3, "甲", 100),
        _row(baseline, 3, "乙", 50),
    ]
    monkeypatch.setattr(daily_metrics, "_rows_between", lambda start_date, end_date: rows)
    monkeypatch.setattr(daily_metrics, "_latest_rows_before", lambda before_date: baseline_rows)

    result = daily_metrics.series(3)

    first, second, third = result["series"]
    assert first["plays"] == 210
    assert first["playsDelta"] == 60
    assert first["hasDeltaBaseline"] is True
    # 乙当天没有快照时沿用上一次所见值，不能把隔日累计全算到甲头上。
    assert second["playsDelta"] == 30
    assert second["hasDeltaBaseline"] is True
    assert third["playsDelta"] == 50
    # 丙首次出现没有历史基线，首日不能把累计 100 当成新增。
    assert third["hasDeltaBaseline"] is False


def test_series_marks_first_snapshot_without_history_as_unknown(monkeypatch):
    today = _day(0)
    monkeypatch.setattr(
        daily_metrics,
        "_rows_between",
        lambda start_date, end_date: [_row(today, 1, "新账号", 3055)],
    )
    monkeypatch.setattr(daily_metrics, "_latest_rows_before", lambda before_date: [])

    day = daily_metrics.series(1)["series"][0]

    assert day["plays"] == 3055
    assert day["playsDelta"] == 0
    assert day["hasDeltaBaseline"] is False
