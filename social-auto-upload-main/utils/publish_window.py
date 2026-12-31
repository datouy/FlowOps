# -*- coding: utf-8 -*-
"""远端作品时间窗口解析：防止标题匹配把历史旧作品认成本次新发布。"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

DEFAULT_TOLERANCE_SECONDS = 120


def parse_publish_timestamp(value: Any) -> float | None:
    """把秒/毫秒时间戳或常见时间字符串解析为本地 epoch 秒；失败返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        stamp = float(value)
        if stamp > 10_000_000_000:
            stamp /= 1000.0
        return stamp if stamp > 0 else None
    text = str(value or "").strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        stamp = float(text)
        if stamp > 10_000_000_000:
            stamp /= 1000.0
        return stamp if stamp > 0 else None
    for fmt in (
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
        "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d",
    ):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    return None


def candidate_in_window(candidate: dict, not_before: float | None) -> bool:
    """候选作品是否满足 not_before 时间下界。"""
    if not_before is None:
        return True
    stamp = parse_publish_timestamp((candidate or {}).get("publish_time"))
    if stamp is None:
        return False
    return stamp >= float(not_before)
