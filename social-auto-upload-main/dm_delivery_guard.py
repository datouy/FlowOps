# -*- coding: utf-8 -*-
"""私信投递闸门：8610 这类"会话级平台限制"的记账与冷静期。

为什么需要它
------------
线上实测（2026-11-29）：

* 同一条 ``oi``：发给客户 125 成功，发给客户 113 连续 3 次 8610；
* 客户 113 手动发送 4 次、**0 成功**；客户 108 发送 5 次、**0 成功**；
* 客户 125 发送 11 次、8 成功。

两个会话的首屏元数据完全一致（``conversation_type=1``、非群、非陌生人、
有 ticket），所以**这不是我们的参数问题**，是平台对该 peer 的私信权限/风控
判定。客户端绕不过去。

能修的是这三件事：
1. **判得早**：进冷静期后不再调用发送接口，避免每点一次就吃一个 8610；
2. **说得清**：把"平台不允许给这个客户发私信"翻译成可执行提示
   （改用评论/电话/引导对方先发消息），而不是让操作员反复点重试；
3. **能自愈**：冷静期到期自动解封；一旦真的发送成功，立刻清零。

策略
----
第 1 次 8610 → 软冷静 ``FLOWOPS_DM_8610_SOFT``（默认 120 秒，避免秒连击）。
第 ``FLOWOPS_DM_8610_STRIKES`` 次（默认 2）起 → 硬冷静
``FLOWOPS_DM_8610_COOLDOWN``（默认 24 小时）。
任何一次真实发送成功都会把计数清零。
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta

_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, "") or default))
    except (TypeError, ValueError):
        return int(default)


def soft_seconds() -> int:
    return max(30, _env_int("FLOWOPS_DM_8610_SOFT", 120))


def cooldown_seconds() -> int:
    return max(300, _env_int("FLOWOPS_DM_8610_COOLDOWN", 24 * 3600))


def strike_limit() -> int:
    return max(1, _env_int("FLOWOPS_DM_8610_STRIKES", 2))


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS dm_delivery_blocks (
        platform TEXT NOT NULL,
        account TEXT NOT NULL DEFAULT '',
        external_user_id TEXT NOT NULL DEFAULT '',
        strikes INTEGER NOT NULL DEFAULT 0,
        blocked_until TEXT NOT NULL DEFAULT '',
        reason TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (platform, account, external_user_id))""")


def _now() -> datetime:
    return datetime.now()


def _parse(value: str) -> datetime | None:
    try:
        return datetime.strptime(str(value or ""), _TIME_FORMAT)
    except ValueError:
        return None


def snapshot(conn: sqlite3.Connection, platform: str, account: str,
             external_user_id: str) -> dict | None:
    ensure_schema(conn)
    row = conn.execute(
        """SELECT * FROM dm_delivery_blocks
            WHERE platform=? AND account=? AND external_user_id=?""",
        (platform, str(account or ""), str(external_user_id or "")),
    ).fetchone()
    return dict(row) if row else None


def blocked(platform: str, account: str, external_user_id: str) -> dict | None:
    """还在冷静期内就返回记录，否则 None。"""
    if not external_user_id:
        return None
    try:
        import dm_ops

        with dm_ops.get_conn() as conn:
            state = snapshot(conn, platform, account, external_user_id)
    except Exception:
        return None
    if not state:
        return None
    until = _parse(state.get("blocked_until"))
    if until is None or until <= _now():
        return None
    remaining = int((until - _now()).total_seconds())
    state["remainingSeconds"] = max(0, remaining)
    return state


def message_for(remaining_seconds: int) -> str:
    if remaining_seconds >= 3600:
        left = f"{max(1, -(-remaining_seconds // 3600))} 小时"
    else:
        left = f"{max(1, -(-remaining_seconds // 60))} 分钟"
    return (
        "抖音暂不允许给该客户发私信（8610）。这是平台对这一会话的限制，"
        "不是账号失效：常见于对方未回关/未回复、陌生私信额度或对方私信权限关闭。"
        f"已进入冷静期 {left}，期间不再重复尝试；建议改用评论回复、电话，"
        "或引导对方先发一条消息。"
    )


def record_failure(platform: str, account: str, external_user_id: str,
                   reason: str = "") -> dict | None:
    """记一次 8610。返回落库后的状态（含剩余秒数）。"""
    if not external_user_id:
        return None
    try:
        import dm_ops

        with dm_ops.get_conn() as conn:
            state = snapshot(conn, platform, account, external_user_id) or {}
            strikes = int(state.get("strikes") or 0) + 1
            window = cooldown_seconds() if strikes >= strike_limit() else soft_seconds()
            until = (_now() + timedelta(seconds=window)).strftime(_TIME_FORMAT)
            conn.execute(
                """INSERT INTO dm_delivery_blocks
                   (platform, account, external_user_id, strikes, blocked_until,
                    reason, updated_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(platform, account, external_user_id) DO UPDATE SET
                     strikes=excluded.strikes,
                     blocked_until=excluded.blocked_until,
                     reason=excluded.reason,
                     updated_at=excluded.updated_at""",
                (
                    platform, str(account or ""), str(external_user_id),
                    strikes, until, str(reason or "")[:300],
                    _now().strftime(_TIME_FORMAT),
                ),
            )
            state = snapshot(conn, platform, account, external_user_id) or {}
    except Exception:
        return None
    parsed = _parse(state.get("blocked_until"))
    state["remainingSeconds"] = (
        max(0, int((parsed - _now()).total_seconds())) if parsed else 0
    )
    return state


def block(platform: str, account: str, external_user_id: str,
          seconds: int | None = None, reason: str = "",
          strikes: int | None = None) -> dict | None:
    """直接把一个会话置成冷静期（人工判定/历史证据足够时用）。"""
    if not external_user_id:
        return None
    window = int(seconds or cooldown_seconds())
    try:
        import dm_ops

        with dm_ops.get_conn() as conn:
            ensure_schema(conn)
            state = snapshot(conn, platform, account, external_user_id) or {}
            count = int(strikes if strikes is not None else (state.get("strikes") or 0) + 1)
            until = (_now() + timedelta(seconds=window)).strftime(_TIME_FORMAT)
            conn.execute(
                """INSERT INTO dm_delivery_blocks
                   (platform, account, external_user_id, strikes, blocked_until,
                    reason, updated_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(platform, account, external_user_id) DO UPDATE SET
                     strikes=excluded.strikes,
                     blocked_until=excluded.blocked_until,
                     reason=excluded.reason,
                     updated_at=excluded.updated_at""",
                (
                    platform, str(account or ""), str(external_user_id),
                    count, until, str(reason or "")[:300],
                    _now().strftime(_TIME_FORMAT),
                ),
            )
            state = snapshot(conn, platform, account, external_user_id) or {}
    except Exception:
        return None
    parsed = _parse(state.get("blocked_until"))
    state["remainingSeconds"] = (
        max(0, int((parsed - _now()).total_seconds())) if parsed else 0
    )
    return state


def clear(platform: str, account: str, external_user_id: str) -> None:
    """真实发送成功 → 清零，下一条照常尝试。"""
    if not external_user_id:
        return
    try:
        import dm_ops

        with dm_ops.get_conn() as conn:
            ensure_schema(conn)
            conn.execute(
                """DELETE FROM dm_delivery_blocks
                    WHERE platform=? AND account=? AND external_user_id=?""",
                (platform, str(account or ""), str(external_user_id or "")),
            )
    except Exception:
        pass


def clear_for_contact(contact_id: int) -> None:
    """按会话 id 解封（入库流程拿不到 external_user_id，只有 contact_id）。"""
    try:
        ki = int(contact_id or 0)
    except (TypeError, ValueError):
        return
    if not ki:
        return
    try:
        import dm_ops

        with dm_ops.get_conn() as conn:
            row = conn.execute(
                "SELECT platform, account, external_user_id FROM dm_contacts WHERE id=?",
                (ki,),
            ).fetchone()
    except Exception:
        return
    if not row:
        return
    clear(str(row["platform"] or ""), str(row["account"] or ""),
          str(row["external_user_id"] or ""))


def decorate_rows(rows: list[dict]) -> None:
    """给会话列表补上"该客户暂不可投递"的标记（一次查询，不逐行）。"""
    if not rows:
        return
    try:
        import dm_ops

        with dm_ops.get_conn() as conn:
            ensure_schema(conn)
            items = conn.execute(
                """SELECT platform, account, external_user_id, strikes,
                          blocked_until, reason FROM dm_delivery_blocks"""
            ).fetchall()
    except Exception:
        return
    index = {
        (str(item["platform"]), str(item["account"] or ""), str(item["external_user_id"])): item
        for item in items
    }
    if not index:
        return
    now = _now()
    for row in rows:
        key = (
            str(row.get("platform") or ""),
            str(row.get("account") or ""),
            str(row.get("external_user_id") or ""),
        )
        state = index.get(key)
        if not state:
            continue
        until = _parse(state["blocked_until"])
        if until is None or until <= now:
            continue
        row["delivery_blocked"] = True
        row["delivery_blocked_until"] = state["blocked_until"]
        row["delivery_blocked_reason"] = (
            dm_reason if (dm_reason := str(state["reason"] or "")) else "平台限制（8610）"
        )
        row["delivery_strikes"] = int(state["strikes"] or 0)
