"""Per-account capability matrix shared by the account API and UI."""
from __future__ import annotations

from typing import Any

from comment_ops import COMMENT_PAGES
from myUtils.platform_registry import PUBLISHERS, supports_verification


DM_PLATFORMS = frozenset({1, 2, 3})


def _item(ok: bool, state: str, reason: str = "") -> dict[str, Any]:
    return {"ok": bool(ok), "state": state, "reason": str(reason or "")[:300]}


def _platform_action(
    supported: bool,
    login_ready: bool,
    login_reason: str,
    *,
    unsupported_reason: str,
    blocked_reason: str,
    ready_reason: str,
) -> dict[str, Any]:
    if not supported:
        return _item(False, "unsupported", unsupported_reason)
    if not login_ready:
        return _item(False, "blocked", blocked_reason or login_reason)
    return _item(True, "ready", ready_reason)


def _publish_capability(
    platform_type: int,
    login_ready: bool,
    login_reason: str,
    publish_check: dict[str, Any],
) -> dict[str, Any]:
    """发布能力 = 平台有入口 + 登录正常 + **该账号最近一次发布自检的结论**。"""
    if platform_type not in PUBLISHERS:
        return _item(False, "unsupported", "当前平台没有注册发布入口")
    if not login_ready:
        return _item(False, "blocked", f"发布登录不可用：{login_reason}")

    outcome = str(publish_check.get("outcome") or "")
    reason = str(publish_check.get("reason") or "")
    checked_at = str(publish_check.get("checkedAt") or "")
    if outcome in ("ineligible", "login_required"):
        return _item(False, "blocked", reason or "发布自检未通过：该账号当前没有发布权限")
    if outcome == "ready":
        suffix = f"（自检于 {checked_at}）" if checked_at else ""
        return _item(True, "ready", f"发布页可达，已通过发布自检{suffix}")
    if outcome in ("risk", "network", "probe_failed"):
        return _item(
            False, "unknown",
            reason or "发布自检没跑通（风控/网络），稍后重试；不影响已排期任务",
        )
    if outcome == "unknown":
        return _item(
            False, "unknown",
            reason or "发布页打开了但没定位到上传入口，可能是改版；请点「发布自检」重试",
        )
    # 从未自检过：保留"可发布"，但明确标出来这是静态能力
    return _item(True, "ready", "已注册发布入口，发布登录正常（未做发布自检）")


def build_account_capabilities(
    account: dict[str, Any],
    dm_state: dict[str, Any] | None = None,
    publish_check: dict[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Calculate login, publish, verification, comments, DM and identity.

    Each capability is derived from its own evidence. In particular, a healthy
    creator-login cookie does not make main-site DM healthy, and either one does
    not imply that comments or remote verification are available.

    ``publish_check`` 是该账号最近一次**发布自检**的结论（见
    ``publish_eligibility``）。有它的时候，"可发布"就不再是"注册表里注册了
    这个平台的发布函数"，而是"这个账号刚刚真的打开过发布页"——静态能力不
    等于这个账号的权限，平台会因为实名/开通/降权把门关掉。
    """
    platform_type = int((account.get("platform") or {}).get("type") or 0)
    cookie = account.get("cookie") or {}
    cookie_exists = bool(cookie.get("exists"))
    cookie_readable = bool(cookie.get("readable", True))
    status = int(account.get("status") or 0)
    fail_reason = str(account.get("failReason") or "")
    login_ready = cookie_exists and cookie_readable and status == 1
    if not cookie_exists:
        login_reason = "登录凭据文件不存在，请重新登录"
    elif not cookie_readable:
        login_reason = str(cookie.get("error") or "登录凭据无法读取，请重新登录")
    elif status != 1:
        login_reason = fail_reason or "发布登录会话未通过健康检查"
    else:
        login_reason = "登录凭据存在且健康检查正常"

    capabilities = {
        "login": _item(
            login_ready,
            "ready" if login_ready else "blocked",
            login_reason,
        ),
        "publish": _publish_capability(
            platform_type, login_ready, login_reason, publish_check or {},
        ),
        "verification": _platform_action(
            supports_verification(platform_type),
            login_ready,
            login_reason,
            unsupported_reason="当前平台尚未接入远端作品回查",
            blocked_reason=f"作品回查需要有效登录：{login_reason}",
            ready_reason="已接入远端作品状态回查",
        ),
        "comments": _platform_action(
            platform_type in COMMENT_PAGES,
            login_ready,
            login_reason,
            unsupported_reason="当前平台尚未接入评论管理",
            blocked_reason=f"评论能力需要有效登录：{login_reason}",
            ready_reason="已接入评论同步与评论操作",
        ),
    }

    if platform_type not in DM_PLATFORMS:
        capabilities["dm"] = _item(
            False, "unsupported", "当前平台尚未接入主站私信同步"
        )
    elif not dm_state:
        capabilities["dm"] = _item(False, "unknown", "尚未取得该账号的私信健康状态")
    else:
        error_kind = str(dm_state.get("errorKind") or "")
        error = str(dm_state.get("lastError") or "")
        last_success = str(dm_state.get("lastSuccessAt") or "")
        if error_kind == "account_expired":
            capabilities["dm"] = _item(
                False, "blocked", error or "主站私信登录已失效，请重新登录"
            )
        elif error_kind == "partial":
            # 登录正常、消息也在同步，只是部分历史会话的详情没读全。
            # 这不该把"私信"判成阻断，否则用户会以为账号掉了。
            capabilities["dm"] = _item(
                True, "ready",
                (
                    f"已同步（最近成功：{last_success}），{error}" if last_success
                    else error or "已同步，部分历史会话未读全"
                ),
            )
        elif error_kind == "probe_unknown":
            # 刚做过检测但暂时读不出列表（网络/风控慢）：保持"未检测"，
            # 但把原因带出来，避免页面只剩一句"尚未取得状态"。
            capabilities["dm"] = _item(
                False, "unknown", error or "暂时没读出会话列表，可稍后重试"
            )
        elif error_kind:
            capabilities["dm"] = _item(
                False, "blocked", error or "私信同步异常"
            )
        elif last_success:
            capabilities["dm"] = _item(
                True, "ready", f"最近成功同步：{last_success}"
            )
        else:
            capabilities["dm"] = _item(
                False, "unknown", "尚未检测：点「检测私信」给出明确结论"
            )

    identity = account.get("identity") or {}
    identity_bound = bool(identity.get("bound"))
    capabilities["identity"] = _item(
        identity_bound,
        "ready" if identity_bound else "blocked",
        (
            f"已绑定平台身份：{identity.get('masked') or ''}"
            if identity_bound
            else "尚未绑定平台侧稳定身份，请重新登录或回填身份"
        ),
    )
    automation = account.get("automation") or {}
    if bool(automation.get("paused")):
        reason = str(
            automation.get("reason") or "自动动作已暂停，请在账号管理中恢复"
        )[:300]
        for key in ("publish", "verification", "comments", "dm"):
            capabilities[key] = _item(False, "blocked", reason)
    return capabilities
