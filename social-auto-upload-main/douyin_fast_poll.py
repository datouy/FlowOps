# -*- coding: utf-8 -*-
"""抖音私信快通道：**推送优先，轮询兜底**。

历史包袱
--------
这里原来是"每 30 秒整包拉一次"：``get_message_by_init``(2043) 单轮返回
45 个会话 + 627 条消息 ≈ **3.0 MB**（实测 3,055,195 B），即
120 次/小时、**350 MB/小时、8.4 GB/天/账号**，而且服务端不压缩。
请求次数看起来不多，带宽和平台侧风控压力根本扛不住。

现在的两条路
------------
1. **推送（默认）**：``douyin_im_ws`` 维持一条 WS 长连接，只收约 1.1 KB 的
   会话变更通知（``message_type=50001``）。收到通知 → 只拉那个会话的增量
   （301，实测 5~68 KB），**不整包重下**。空闲时一个 HTTP 请求都不发。
2. **兜底（推不通时）**：WS 连不上/断开，退回直连轮询，并且用**退避**而不是
   固定 30 秒（30→60→120→300→600 秒，有新消息立刻回到 30 秒）。

另外保留一条**静默兜底**：推送健康但长时间没有任何事件时，每
``FLOWOPS_DM_WS_SAFETY``（默认 3600 秒）主动整包对一次账，防止推送悄悄丢帧。
30 分钟一次的全量同步是主对账，这里只是第二道保险。

环境变量
--------
``FLOWOPS_DM_FOPL_POLL`` 不存在；开关是 ``FLOWOPS_DM_FAST_POLL``（0 关闭整条快通道）
``FLOWOPS_DM_FAST_INTERVAL``   兜底轮询的基准间隔，默认 30（秒）
``FLOWOPS_DM_FAST_LIMIT``      整包兜底时最多看多少个会话，默认 20
``FLOWOPS_DM_FAST_DAYS``       兜底只补最近几天，默认 1
``FLOWOPS_DM_WS_SAFETY``       推送健康时多久强制整包对账一次，默认 1800（秒）
``FLOWOPS_DM_WS_FALLBACK_MAX`` 兜底退避上限，默认 600（秒）
"""
from __future__ import annotations

import os
import threading
import time

from loguru import logger

_FAST_LOCK = threading.Lock()
_FAST_STATE: dict = {
    "started": False,
    "stop": threading.Event(),
    "index": 0,
    "rounds": 0,
    "errors": 0,
    "push_rounds": 0,
    "http_rounds": 0,
    "idle_level": 0,
    "last": {},
}
# 每个账号最近一次"真正读到"的时间（monotonic）。给后台全量同步让路用。
_LAST_SCAN: dict[int, float] = {}


def note_scan(account_id, at: float | None = None) -> None:
    try:
        key = int(account_id or 0)
    except (TypeError, ValueError):
        return
    if key:
        _LAST_SCAN[key] = float(at if at is not None else time.monotonic())


def last_scan_age(account_id) -> float | None:
    """距最近一次成功快轮询过了多少秒；没扫过返回 None。"""
    try:
        key = int(account_id or 0)
    except (TypeError, ValueError):
        return None
    at = _LAST_SCAN.get(key)
    if at is None:
        return None
    return max(0.0, time.monotonic() - at)


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, "") or default))
    except (TypeError, ValueError):
        return int(default)


def _fast_accounts() -> list[dict]:
    """当前可轮询的抖音账号（排除被策略暂停的）。"""
    try:
        import account_safety
        from dm_platform_common import account_rows

        rows = account_rows(3, include_paused=False)
        return account_safety.filter_active_accounts(rows)
    except Exception as exc:
        logger.debug("快通道读取账号失败: {}", exc)
        return []


def _record_fast_state(account: dict, result: dict, error: str) -> None:
    """把快通道的检查时间/结果写进账号同步健康度（不覆盖历史补采状态）。"""
    try:
        import dm_ops

        account_id = int(account.get("id") or 0)
        if not account_id:
            return
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        imported = int((result or {}).get("imported") or 0)
        with dm_ops.get_conn() as conn:
            row = conn.execute(
                "SELECT last_error_kind FROM dm_account_sync_state "
                "WHERE platform='抖音' AND account_key=?",
                (str(account_id),),
            ).fetchone()
            kind = str((row["last_error_kind"] if row else "") or "")
            if error:
                kind = "error"
            else:
                # 这一轮读成功就是把上一次的失败清掉。只清 probe_unknown/error
                # 会让 network / timeout 这类分类永远挂在健康度上。
                kind = ""
            conn.execute(
                """INSERT INTO dm_account_sync_state
                   (platform, account_key, account_name, last_success_at,
                    last_error, last_error_kind, last_checked_at, last_imported)
                   VALUES (?,?,?,?,?,?,?,?)
                   ON CONFLICT(platform, account_key) DO UPDATE SET
                     account_name=excluded.account_name,
                     last_checked_at=excluded.last_checked_at,
                     last_error=excluded.last_error,
                     last_error_kind=excluded.last_error_kind,
                     last_success_at=CASE WHEN excluded.last_error=''
                                          THEN excluded.last_checked_at
                                          ELSE dm_account_sync_state.last_success_at END,
                     last_imported=excluded.last_imported""",
                (
                    "抖音", str(account_id), str(account.get("userName") or ""),
                    now if not error else "", str(error or "")[:500], kind, now, imported,
                ),
            )
    except Exception as exc:
        logger.debug("写入快通道状态失败: {}", exc)


def _run_scan(account: dict, scan: dict | None, transport: str) -> dict:
    """把一份 scan 结果灌进同步流程（不碰浏览器）。"""
    from douyin_dm_sync import _sync_account

    settings = {
        "max_conversations": _env_int("FLOWOPS_DM_FAST_LIMIT", 20),
        "history_days": _env_int("FLOWOPS_DM_FAST_DAYS", 1),
        "recent_only": True,
    }
    started = time.monotonic()
    result = _sync_account(
        settings, account, quick=True, api_only=True, keep_session=True,
        skip_media=True, scan_override=scan,
    )
    result["duration_ms"] = int((time.monotonic() - started) * 1000)
    result["fastPoll"] = True
    result["transport"] = transport
    return result


def _full_round(account: dict) -> dict:
    """整包直连（3 MB）。只在兜底/对账时用，不是常态。"""
    from douyin_im_read import build_scan_direct

    scan = None
    try:
        scan = build_scan_direct(
            account, limit=_env_int("FLOWOPS_DM_FAST_LIMIT", 20),
        )
    except Exception as exc:
        logger.info("抖音整包直连不可用，回退浏览器路径: {}", exc)
    return _run_scan(account, scan, "im_api_direct")


def fast_poll_account(account: dict, scan: dict | None = None) -> dict:
    """对单个账号做一次"只收新消息"的读取。

    ``scan`` 由调用方给（推送驱动的单会话增量）；不传则整包直连。
    """
    if scan is not None:
        return _run_scan(account, scan, "im_api_push")
    return _full_round(account)


def _fallback_gap() -> int:
    """WS 不通时的退避间隔：30 → 60 → 120 → 300 → 600 秒。"""
    base = max(10, _env_int("FLOWOPS_DM_FAST_INTERVAL", 30))
    cap = max(base, _env_int("FLOWOPS_DM_WS_FALLBACK_MAX", 600))
    level = int(_FAST_STATE.get("idle_level") or 0)
    gap = base * (2 ** min(level, 5))
    # ±15% 抖动：多账号不会同一秒撞在一起
    jitter = int(gap * 0.15)
    shift = int(time.time()) % max(1, jitter * 2 + 1) - jitter if jitter else 0
    return max(base, min(cap, gap + shift))


def _push_safety_seconds() -> int:
    # 默认 1 小时：30 分钟一次的全量同步已经在对账，这里只做"第二道保险"，
    # 调成 30 分钟会和全量重复，等于白多下 3 MB。
    return max(60, _env_int("FLOWOPS_DM_WS_SAFETY", 3600))


def _handle_push(account: dict, lane, ws_module) -> bool:
    """有推送事件就处理一个账号，返回是否真的干了活。"""
    conversation_ids = lane.take_pending()
    if not conversation_ids:
        return False
    scan = None
    try:
        from douyin_im_read import build_scan_conversation

        scan = build_scan_conversation(account, sorted(conversation_ids))
    except Exception as exc:
        logger.info("推送增量失败，改走整包: {}", exc)
        scan = None
    if scan is None:
        # 会话不在库里（新会话/群）或 self_id 缺失：整包一次把它带回来。
        logger.info(
            "推送信号对应会话不在库中，改走整包 会话={}",
            ",".join(sorted(conversation_ids))[:120],
        )
        result = _full_round(account)
        _FAST_STATE["http_rounds"] += 1
    else:
        result = fast_poll_account(account, scan=scan)
        _FAST_STATE["push_rounds"] += 1
    _finish(account, result)
    if int(result.get("imported") or 0) > 0:
        _FAST_STATE["idle_level"] = 0
    return True


def _finish(account: dict, result: dict) -> None:
    _FAST_STATE["rounds"] += 1
    _FAST_STATE["last"] = {
        "at": time.strftime("%H:%M:%S"),
        "account": account.get("userName") or "",
        "durationMs": result.get("duration_ms"),
        "imported": int(result.get("imported") or 0),
        "scanned": int(result.get("scanned") or 0),
        "transport": result.get("transport"),
    }
    note_scan(account.get("id"))
    _record_fast_state(account, result, "")
    logger.info(
        "快通道完成 账号={} 通道={} 耗时={}ms 扫描={} 新入库={}",
        account.get("userName"), result.get("transport"), result.get("duration_ms"),
        result.get("scanned"), result.get("imported"),
    )


def start_fast_poll(interval: int | None = None) -> bool:
    if _env_int("FLOWOPS_DM_FAST_POLL", 1) <= 0:
        logger.info("FLOWOPS_DM_FAST_POLL=0，私信快通道未启动")
        return False
    with _FAST_LOCK:
        if _FAST_STATE["started"]:
            return True
        _FAST_STATE["started"] = True
        _FAST_STATE["stop"].clear()

    def _loop() -> None:
        runtime_guard = None
        try:
            import runtime_guard as _guard

            runtime_guard = _guard
            runtime_guard.register(
                "dm-fast-poll", description="私信快通道（推送优先）",
                interval=60, launcher=restart_fast_poll,
            )
        except Exception:
            pass
        last_direct = time.monotonic()
        while not _FAST_STATE["stop"].is_set():
            # 心跳表示"这条线程还活着"：推送通道健康时空闲是正常状态，
            # 不能因为"没有活干"就被看门狗判死重启（以前就是这么误杀的）。
            if runtime_guard is not None:
                runtime_guard.beat("dm-fast-poll")
            accounts = _fast_accounts()
            if not accounts:
                _FAST_STATE["stop"].wait(30)
                continue
            try:
                import douyin_im_ws as ws_module

                lanes = ws_module.ensure_started(accounts)
            except Exception as exc:
                logger.warning("推送通道初始化失败，退回轮询: {}", exc)
                ws_module, lanes = None, []

            worked = False
            for account, lane in zip(accounts, lanes):
                if not lane.connected:
                    continue
                if lane.wait(1.5):
                    try:
                        worked = _handle_push(account, lane, ws_module) or worked
                    except Exception as exc:
                        _FAST_STATE["errors"] += 1
                        logger.warning("推送增量处理失败: {}", exc)
                        _record_fast_state(account, {}, str(exc)[:200])
            if worked:
                if runtime_guard is not None:
                    runtime_guard.beat("dm-fast-poll")
                continue

            # 没有任何推送事件：先看是不是还在握手宽限期
            starting = False
            if lanes and ws_module is not None:
                for account, lane in zip(accounts, lanes):
                    if lane.connected:
                        continue
                    if ws_module.ready(account) and lane.grace_left() > 0:
                        # 有 self_id（连得上），只是还没握完手：等它，别整包重下
                        starting = True
                        break
            if starting:
                _FAST_STATE["stop"].wait(2)
                continue

            if lanes and all(lane.connected for lane in lanes):
                # 推送健康。只在长时间无事件时整包对账一次，防止静默丢帧。
                if time.monotonic() - last_direct >= _push_safety_seconds():
                    account = accounts[_FAST_STATE["index"] % len(accounts)]
                    _FAST_STATE["index"] += 1
                    try:
                        result = _full_round(account)
                        _FAST_STATE["http_rounds"] += 1
                        _finish(account, result)
                        last_direct = time.monotonic()
                        if runtime_guard is not None:
                            runtime_guard.beat("dm-fast-poll")
                    except Exception as exc:
                        _FAST_STATE["errors"] += 1
                        logger.warning("推送对账失败: {}", exc)
                _FAST_STATE["stop"].wait(3)
                continue

            # 推送不通：退避轮询
            account = accounts[_FAST_STATE["index"] % len(accounts)]
            _FAST_STATE["index"] += 1
            try:
                result = _full_round(account)
                _FAST_STATE["http_rounds"] += 1
                _finish(account, result)
                last_direct = time.monotonic()
                if int(result.get("imported") or 0) > 0:
                    _FAST_STATE["idle_level"] = 0
                else:
                    _FAST_STATE["idle_level"] = int(_FAST_STATE.get("idle_level") or 0) + 1
                if runtime_guard is not None:
                    runtime_guard.beat("dm-fast-poll")
            except Exception as exc:
                _FAST_STATE["errors"] += 1
                logger.warning("快通道失败 账号={}: {}", account.get("userName"), exc)
                _record_fast_state(account, {}, str(exc)[:200])
                _FAST_STATE["idle_level"] = int(_FAST_STATE.get("idle_level") or 0) + 1
                if runtime_guard is not None:
                    runtime_guard.beat("dm-fast-poll", ok=False, error=str(exc))
            gap = _fallback_gap()
            logger.info(
                "推送不可用，{} 秒后轮询兜底（第 {} 级退避）",
                gap, int(_FAST_STATE.get("idle_level") or 0),
            )
            _FAST_STATE["stop"].wait(gap)

    threading.Thread(target=_loop, name="dm-fast-poll", daemon=True).start()
    logger.info(
        "私信快通道已启动：推送优先（WS），兜底轮询基准 {} 秒",
        _env_int("FLOWOPS_DM_FAST_INTERVAL", 30),
    )
    return True


def restart_fast_poll() -> None:
    """看门狗用：线程意外退出后重新拉起。"""
    with _FAST_LOCK:
        _FAST_STATE["started"] = False
    start_fast_poll()


def stop_fast_poll() -> None:
    with _FAST_LOCK:
        _FAST_STATE["started"] = False
    _FAST_STATE["stop"].set()
    try:
        import douyin_im_ws as ws_module

        ws_module.stop_all()
    except Exception:
        pass


def fast_poll_status() -> dict:
    push = {}
    try:
        import douyin_im_ws as ws_module

        push = ws_module.state()
    except Exception:
        push = {"lanes": [], "connected": 0, "total": 0}
    return {
        "started": bool(_FAST_STATE["started"]),
        "interval": _env_int("FLOWOPS_DM_FAST_INTERVAL", 30),
        "limit": _env_int("FLOWOPS_DM_FAST_LIMIT", 20),
        "rounds": int(_FAST_STATE["rounds"]),
        "errors": int(_FAST_STATE["errors"]),
        "pushRounds": int(_FAST_STATE["push_rounds"]),
        "httpRounds": int(_FAST_STATE["http_rounds"]),
        "idleLevel": int(_FAST_STATE["idle_level"]),
        "push": push,
        "last": dict(_FAST_STATE["last"]),
    }
