# -*- coding: utf-8 -*-
"""发布自检：这个账号**现在到底能不能发**，别等到排期跑起来才发现。

为什么需要它
------------
账号"登录态正常"（cookie 有效、``user_info.status=1``）**不等于能发布**：

* 平台要求实名/开通权限/绑定手机，登录页能进、发布页进不去；
* 账号能登录但没有创作者/上传入口（换主体、被降权、频道未创建）；
* 新接入的适配器第一次跑，谁也不知道选择器对不对。

蚁小二的 ``getPlatformUserInfo()`` 会带回"是否可发布"再决定要不要投任务；
我们原来只是按"注册表里有这个平台的发布函数"就显示「可发布」——那是**静态能力**，
不是这个账号的真实状态。于是"发布全失败但账号显示正常"会一直查不出原因。

本模块做的事：用该账号**自己的持久 profile**（同指纹/同代理/同租约）打开它的
发布页，只做**只读判断**——不上传、不填表、不发布：

    ready           发布页可达且出现上传入口
    ineligible      被权限/实名/开通/绑定类提示挡住（带原文原因）
    login_required  被踢回登录页（需要重新扫码）
    risk            风控/验证码页（不是失效，稍后再试）
    network         超时/不可达
    unknown         页面打开了但判断不了（附证据，便于补选择器）

结论落 ``account_publish_checks`` 表（只追加），接口与账号卡片读它，
发布前预检也会参考它。
"""
from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from loguru import logger

from conf import BASE_DIR
from db_utils import connect
from utils.account_serial import account_key, account_serial

SCHEMA_LOCK = threading.Lock()
_INITIALIZED: set[str] = set()

#: 自检结论
OUTCOMES = frozenset({
    "ready", "ineligible", "login_required", "risk", "network", "unknown", "probe_failed",
})

#: 只有这些结论代表"现在真的发不了"，其余表示"环境问题，稍后重试"
BLOCKED_OUTCOMES = frozenset({"ineligible", "login_required"})

#: 各平台的发布页 + 判定特征。
#:
#: ``blocked_markers`` 是"登录没问题但没权限"的典型文案；``ready_selectors``
#: 是发布页**只有能发时**才有的元素。两个都尽量多列，宁可 unknown 也不要误判 ready。
PLATFORM_PUBLISH_PROBES: dict[int, dict[str, Any]] = {
    1: {
        "label": "小红书",
        "url": "https://creator.xiaohongshu.com/publish/publish",
        "login_url_hints": ("login", "passport", "website-login"),
        "blocked_markers": ("实名认证", "完成实名", "开通创作", "绑定手机", "暂无权限"),
        "ready_selectors": ("input[type=file]", ".upload-wrapper", "[class*='upload']"),
    },
    2: {
        "label": "视频号",
        "url": "https://channels.weixin.qq.com/platform/post/create",
        "login_url_hints": ("login", "oauth", "passport"),
        "blocked_markers": ("未实名", "请先完成实名", "无发布权限", "账号异常"),
        "ready_selectors": ("input[type=file]", ".post-create", "[class*='upload']"),
    },
    3: {
        "label": "抖音",
        "url": "https://creator.douyin.com/creator-micro/content/upload",
        "login_url_hints": ("login", "passport", "sso"),
        "blocked_markers": ("实名认证", "去认证", "暂无发布权限", "绑定手机号", "账号被封禁"),
        "ready_selectors": ("input[type=file]", "[class*='upload']", "[data-e2e='upload']"),
    },
    4: {
        "label": "快手",
        "url": "https://cp.kuaishou.com/article/publish/video",
        "login_url_hints": ("login", "passport", "id.kuaishou.com"),
        "blocked_markers": ("实名认证", "开通", "暂无权限", "绑定手机"),
        "ready_selectors": ("input[type=file]", "[class*='upload']"),
    },
    5: {
        "label": "微博",
        "url": "https://weibo.com/upload/channel",
        "login_url_hints": ("login", "passport", "signin"),
        "blocked_markers": ("实名认证", "绑定手机", "无权限"),
        "ready_selectors": ("input[type=file]", "[class*='upload']"),
    },
    6: {
        "label": "百家号",
        "url": "https://baijiahao.baidu.com/builder/rc/edit?type=videoV2",
        "login_url_hints": ("login", "passport", "wappass"),
        "blocked_markers": ("实名认证", "请先实名", "暂无发文权限", "绑定手机"),
        "ready_selectors": ("input[type=file]", "[class*='upload']"),
    },
    7: {
        "label": "虎扑",
        "url": "https://bbs.hupu.com/newpost?tabkey=2",
        "login_url_hints": ("passport.hupu.com", "/login"),
        "blocked_markers": ("实名认证", "绑定手机", "没有权限", "等级不足"),
        "ready_selectors": ("input[type=file]", "button:has-text('上传视频')"),
    },
    8: {
        "label": "YouTube",
        "url": "https://studio.youtube.com",
        "login_url_hints": ("accounts.google.com", "/signin", "/login"),
        "blocked_markers": ("Verify your account", "verify your identity", "Create a channel"),
        "ready_selectors": ("input[type=file]", "#upload-picker", "ytcp-uploads-file-picker"),
    },
    9: {
        "label": "TikTok",
        "url": "https://www.tiktok.com/tiktokstudio/upload?lang=en",
        "login_url_hints": ("/login", "passport", "signin"),
        "blocked_markers": ("Verify to continue", "Complete your profile", "Account is restricted"),
        "ready_selectors": ("input[type=file]", "[class*='upload']"),
    },
    10: {
        "label": "支付宝生活号",
        "url": "https://c.alipay.com/page/content-creation/posts",
        "login_url_hints": ("auth.alipay.com", "/login"),
        "blocked_markers": ("实名认证", "请先开通", "无发布权限", "绑定手机"),
        "ready_selectors": ("input[type=file]", "[class*='upload']"),
    },
}

#: 页面正文里出现这些 = 登录页（和 URL 判定互为兜底）
LOGIN_TEXT_MARKERS = (
    "扫码登录", "登录后查看", "请先登录", "Sign in", "Log in",
)

#: 出现这些 = 风控，不是失效
RISK_MARKERS = (
    "安全验证", "请完成验证", "验证码", "环境异常", "操作过于频繁",
    "unusual traffic", "too many requests",
)


def _base_dir(base_dir: str | Path | None = None) -> Path:
    return Path(base_dir or BASE_DIR).expanduser().resolve()


def db_path(base_dir: str | Path | None = None) -> Path:
    return _base_dir(base_dir) / "db" / "database.db"


def now_text(value: datetime | None = None) -> str:
    return (value or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def init_schema(base_dir: str | Path | None = None) -> None:
    path = str(db_path(base_dir))
    with SCHEMA_LOCK:
        if path in _INITIALIZED:
            return
        with connect(path, timeout=30) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS account_publish_checks (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id  INTEGER NOT NULL,
                    platform    INTEGER NOT NULL DEFAULT 0,
                    checked_at  TEXT    NOT NULL,
                    outcome     TEXT    NOT NULL DEFAULT '',
                    can_publish INTEGER NOT NULL DEFAULT 0,
                    reason      TEXT    NOT NULL DEFAULT '',
                    evidence    TEXT    NOT NULL DEFAULT '',
                    duration_ms INTEGER NOT NULL DEFAULT 0
                )"""
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_publish_checks_account "
                "ON account_publish_checks(account_id, checked_at)"
            )
            conn.commit()
        _INITIALIZED.add(path)


def reset_for_tests() -> None:
    with SCHEMA_LOCK:
        _INITIALIZED.clear()


# --------------------------------------------------------------- 判定（纯函数）

def classify(
    *,
    url: str = "",
    body: str = "",
    upload_inputs: int = 0,
    ready_selector: str = "",
    error_kind: str = "",
    login_hints: tuple[str, ...] | list[str] = (),
    blocked_markers: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    """把页面观察翻译成结论；顺序固定：网络 → 登录 → 风控 → 权限 → 就绪 → 未知。"""
    if error_kind:
        return {
            "outcome": "network",
            "canPublish": False,
            "reason": "发布页访问超时或平台不可达",
        }
    lowered_url = str(url or "").lower()
    text = str(body or "")
    if any(hint.lower() in lowered_url for hint in login_hints):
        return {
            "outcome": "login_required",
            "canPublish": False,
            "reason": "发布页把会话踢回了登录页，需要重新扫码",
        }
    if any(marker in text for marker in LOGIN_TEXT_MARKERS) and not upload_inputs:
        return {
            "outcome": "login_required",
            "canPublish": False,
            "reason": "发布页出现登录提示，需要重新扫码",
        }
    for marker in RISK_MARKERS:
        if marker in text:
            return {
                "outcome": "risk",
                "canPublish": False,
                "reason": f"发布页触发风控提示（{marker}），稍后重试",
            }
    for marker in blocked_markers:
        if marker in text:
            return {
                "outcome": "ineligible",
                "canPublish": False,
                "reason": f"平台提示「{marker}」，该账号当前没有发布权限",
            }
    if upload_inputs > 0 or ready_selector:
        return {
            "outcome": "ready",
            "canPublish": True,
            "reason": (
                f"发布页可达，已定位上传入口（{ready_selector}）"
                if ready_selector
                else f"发布页可达，检测到 {upload_inputs} 个上传控件"
            ),
        }
    return {
        "outcome": "unknown",
        "canPublish": False,
        "reason": "发布页打开了，但没看到上传入口也没有权限提示；可能是改版或加载未完成",
    }


def target_for(platform: int | str | None) -> dict[str, Any] | None:
    try:
        return PLATFORM_PUBLISH_PROBES.get(int(platform or 0))
    except (TypeError, ValueError):
        return None


def supported_platforms() -> tuple[int, ...]:
    return tuple(sorted(PLATFORM_PUBLISH_PROBES))


# --------------------------------------------------------------- 落库

def record(
    account_id: int,
    platform: int | str,
    outcome: str,
    *,
    can_publish: bool = False,
    reason: str = "",
    evidence: str = "",
    duration_ms: int = 0,
    base_dir: str | Path | None = None,
) -> int:
    result = str(outcome or "").strip()
    if result not in OUTCOMES:
        result = "unknown"
    try:
        init_schema(base_dir)
        with connect(db_path(base_dir), timeout=30) as conn:
            cursor = conn.execute(
                """INSERT INTO account_publish_checks
                   (account_id, platform, checked_at, outcome, can_publish, reason, evidence, duration_ms)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    int(account_id), int(platform or 0), now_text(), result,
                    1 if can_publish else 0, str(reason or "")[:400],
                    str(evidence or "")[:2000], max(0, int(duration_ms or 0)),
                ),
            )
            conn.commit()
            return int(cursor.lastrowid or 0)
    except Exception:
        return 0


def rows(account_id: int, limit: int = 10, base_dir: str | Path | None = None) -> list[dict[str, Any]]:
    try:
        init_schema(base_dir)
        with connect(db_path(base_dir), timeout=15) as conn:
            cursor = conn.execute(
                "SELECT * FROM account_publish_checks WHERE account_id=? ORDER BY id DESC LIMIT ?",
                (int(account_id), max(1, int(limit or 10))),
            )
            return [dict(row) for row in cursor.fetchall()]
    except Exception:
        return []


def state_for(account_id: int, base_dir: str | Path | None = None) -> dict[str, Any]:
    latest = rows(account_id, limit=1, base_dir=base_dir)
    if not latest:
        return {
            "checkedAt": "", "outcome": "", "canPublish": None,
            "reason": "", "evidence": "", "blocked": False,
        }
    row = latest[0]
    outcome = str(row.get("outcome") or "")
    return {
        "checkedAt": row.get("checked_at") or "",
        "outcome": outcome,
        "canPublish": bool(row.get("can_publish")),
        "reason": row.get("reason") or "",
        "evidence": row.get("evidence") or "",
        "blocked": outcome in BLOCKED_OUTCOMES,
    }


def latest_by_account(base_dir: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """一次取全部账号的最新结论（账号列表页避免 N+1）。"""
    try:
        init_schema(base_dir)
        with connect(db_path(base_dir), timeout=15) as conn:
            cursor = conn.execute(
                """SELECT c.* FROM account_publish_checks c
                   JOIN (SELECT account_id, MAX(id) AS max_id
                         FROM account_publish_checks GROUP BY account_id) m
                     ON c.id = m.max_id"""
            )
            result: dict[str, dict[str, Any]] = {}
            for row in cursor.fetchall():
                item = dict(row)
                outcome = str(item.get("outcome") or "")
                result[str(item["account_id"])] = {
                    "checkedAt": item.get("checked_at") or "",
                    "outcome": outcome,
                    "canPublish": bool(item.get("can_publish")),
                    "reason": item.get("reason") or "",
                    "blocked": outcome in BLOCKED_OUTCOMES,
                }
            return result
    except Exception:
        return {}


def prune(*, keep_days: int = 400, per_account: int = 0, base_dir=None) -> int:
    """按保留期限和每账号条数上限清理发布自检记录，返回删除条数。

    自检表只追加不删除，随账号反复预检会一直涨，需要纳入统一维护任务。
    """
    keep_days = max(1, int(keep_days or 400))
    per_account = max(0, int(per_account or 0))
    deleted = 0
    try:
        init_schema(base_dir)
        with connect(db_path(base_dir), timeout=30) as conn:
            cutoff = now_text(datetime.now() - timedelta(days=keep_days))
            deleted += int(conn.execute(
                "DELETE FROM account_publish_checks WHERE checked_at < ?", (cutoff,),
            ).rowcount or 0)
            if per_account:
                deleted += int(conn.execute(
                    """
                    DELETE FROM account_publish_checks
                    WHERE id IN (
                        SELECT id FROM (
                            SELECT id, ROW_NUMBER() OVER (
                                PARTITION BY account_id ORDER BY id DESC
                            ) AS rn
                            FROM account_publish_checks
                        ) WHERE rn > ?
                    )
                    """,
                    (per_account,),
                ).rowcount or 0)
            conn.commit()
    except Exception:
        pass
    return deleted


# --------------------------------------------------------------- 探针

def _account_row(account_id: int, base_dir: str | Path | None = None) -> dict[str, Any] | None:
    try:
        with connect(db_path(base_dir), timeout=15) as conn:
            row = conn.execute("SELECT * FROM user_info WHERE id=?", (int(account_id),)).fetchone()
        return dict(row) if row else None
    except Exception:
        return None


async def probe_publish(account: dict[str, Any], *, headless: bool = True,
                        stop_seconds: float = 5.0) -> dict[str, Any]:
    """用账号自己的 profile 打开发布页，只读判断能否发布。"""
    from patchright.async_api import async_playwright

    from utils.account_browser import persistent_account_context

    platform = int(account.get("type") or 0)
    target = target_for(platform)
    if target is None:
        return {"outcome": "unknown", "canPublish": False,
                "reason": f"平台 {platform} 还没有发布页配置", "evidence": ""}
    cookie_path = Path(BASE_DIR) / "cookiesFile" / str(account.get("filePath") or "")
    evidence: list[str] = []

    async with async_playwright() as playwright:
        async with persistent_account_context(
            playwright,
            cookie_path,
            account_id=account.get("id"),
            headless=headless,
            channel="chromium",
        ) as context:
            page = await context.new_page()
            error_kind = ""
            try:
                await page.goto(target["url"], wait_until="domcontentloaded", timeout=45000)
                await page.wait_for_timeout(int(max(1.0, stop_seconds) * 1000))
            except Exception as exc:
                error_kind = f"{type(exc).__name__}: {exc}"[:200]
            body = ""
            try:
                body = await page.locator("body").inner_text(timeout=4000)
            except Exception:
                body = ""
            upload_inputs = 0
            try:
                upload_inputs = int(await page.locator("input[type=file]").count())
            except Exception:
                upload_inputs = 0
            ready_selector = ""
            for selector in target.get("ready_selectors") or ():
                if selector == "input[type=file]":
                    continue
                try:
                    if int(await page.locator(selector).count()) > 0:
                        ready_selector = selector
                        break
                except Exception:
                    continue
            final_url = ""
            try:
                final_url = str(page.url or "")
            except Exception:
                final_url = ""
            evidence.append(f"url={final_url.split('?', 1)[0][:160]}")
            evidence.append(f"body={body.strip().replace(chr(10), ' ')[:200]}")
            evidence.append(f"fileInputs={upload_inputs}")
            try:
                await page.close()
            except Exception:
                pass

    verdict = classify(
        url=final_url,
        body=body,
        upload_inputs=upload_inputs,
        ready_selector=ready_selector,
        error_kind=error_kind,
        login_hints=target.get("login_url_hints") or (),
        blocked_markers=target.get("blocked_markers") or (),
    )
    verdict["evidence"] = " | ".join(evidence)
    return verdict


def _probe_headless() -> bool:
    import os

    raw = str(os.environ.get("FLOWOPS_PUBLISH_CHECK_HEADLESS", "1")).strip().lower()
    return raw not in ("0", "false", "no", "off")


def _check_timeout() -> float:
    """发布预检总超时（含浏览器启动/关闭与 Profile 锁）。"""
    import os

    from utils import browser_timeout

    raw = str(os.environ.get("FLOWOPS_PUBLISH_CHECK_TIMEOUT", "")).strip()
    try:
        value = float(raw)
        if value > 0:
            return value
    except (TypeError, ValueError):
        pass
    return browser_timeout.read_timeout(default=180.0)


def run_publish_check(account_id: int, *, base_dir: str | Path | None = None) -> dict[str, Any]:
    """同步入口：跑一次发布自检并落库。给接口/脚本用。"""
    account = _account_row(account_id, base_dir=base_dir)
    if account is None:
        return {"accountId": int(account_id), "outcome": "probe_failed",
                "canPublish": False, "reason": "账号不存在", "blocked": False}
    platform = int(account.get("type") or 0)
    started = time.monotonic()
    lease = account_serial(
        account_key(platform, account.get("userName"), account_id, account.get("filePath")),
        timeout=240.0,
    )
    try:
        lease.__enter__()
    except Exception as exc:
        return {
            "accountId": int(account_id), "platform": platform,
            "outcome": "probe_failed", "canPublish": False, "blocked": False,
            "reason": f"账号正被其他任务占用: {exc}"[:300], "checkedAt": now_text(),
        }
    try:
        from utils import browser_timeout

        result = asyncio.run(browser_timeout.run_with_deadline(
            probe_publish(account, headless=_probe_headless()),
            timeout=_check_timeout(),
            label="发布预检",
        ))
    except Exception as exc:
        logger.warning("账号 {} 发布自检异常: {}", account_id, exc)
        result = {
            "outcome": "probe_failed", "canPublish": False,
            "reason": f"{type(exc).__name__}: {exc}"[:300], "evidence": "",
        }
    finally:
        try:
            lease.__exit__(None, None, None)
        except Exception:
            pass
    duration_ms = int((time.monotonic() - started) * 1000)
    outcome = str(result.get("outcome") or "unknown")
    can_publish = bool(result.get("canPublish"))
    reason = str(result.get("reason") or "")
    evidence = str(result.get("evidence") or "")
    record(
        account_id, platform, outcome,
        can_publish=can_publish, reason=reason, evidence=evidence,
        duration_ms=duration_ms, base_dir=base_dir,
    )
    payload = {
        "accountId": int(account_id),
        "accountName": account.get("userName") or "",
        "platform": platform,
        "outcome": outcome,
        "canPublish": can_publish,
        "reason": reason,
        "evidence": evidence,
        "durationMs": duration_ms,
        "checkedAt": now_text(),
        "blocked": outcome in BLOCKED_OUTCOMES,
    }
    logger.info(
        "发布自检 account={} platform={} outcome={} canPublish={} ({}ms)",
        account_id, platform, outcome, can_publish, duration_ms,
    )
    return payload
