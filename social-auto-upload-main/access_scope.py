# -*- coding: utf-8 -*-
"""令牌身份（角色 / 权限点 / 账号范围）在接口层的真正落地。

``runtime_config.in_scope`` 与 ``has_permission`` 早就能回答"这个令牌能不能
操作这个账号"，但后端路由从来没调用过它们——带 scope 的运营令牌照样能看到
全部账号、全部发布任务和全部私信会话，多人协作等于没做。

这个模块把两个原语收敛成路由可以直接调用的助手：

* :func:`current_identity` —— 当前请求的身份。**未启用访问令牌**时返回
  ``None``（本机单用户模式），此时不做任何限制，行为与改造前一致。
* :func:`has_permission` —— 权限点判断（未启用鉴权时一律放行）。
* :func:`account_in_scope` —— 账号是否在令牌范围内（id / 账号名 / Cookie 文件名
  三种标识都认）。
* :func:`filter_accounts` / :func:`filter_rows_by_scope` —— 按范围过滤列表。
* :func:`filter_jobs` —— 按范围过滤发布任务与发布记录（它们只记账号文件名，
  需要先还原成账号才能判断）。
* :func:`filter_account_pairs` —— 按范围过滤私信侧的 ``(平台, 账号名)`` 组合。

约定：范围受限且目标不在范围内时一律**拒绝**（403），而不是静默返回空
列表——让越权行为可被发现，而不是被当成"没有数据"。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Sequence
from urllib.parse import unquote, urlsplit

from contextlib import contextmanager
import threading
from flask import g, has_app_context, has_request_context, jsonify

import conf
import runtime_config
from db_utils import connect

# 账号表 -> 平台中文名。私信侧用平台中文名标识账号，这里保持一致。
PLATFORM_LABELS = {
    1: "小红书", 2: "视频号", 3: "抖音",
    4: "快手", 5: "微博", 6: "百家号",
    7: "虎扑", 8: "YouTube", 9: "TikTok", 10: "支付宝生活号",
}

# 账号行里可能出现的标识字段。
_ID_KEYS = ("id", "account_id")
_NAME_KEYS = ("name", "userName", "account_name")
_FILE_KEYS = ("filePath", "cookie_path", "cookie")


# ---------------------------------------------------------------- 身份

def current_identity() -> dict | None:
    """当前请求或后台任务模拟身份的身份对象。"""
    ctx_stack = getattr(_CONTEXT_LOCAL, "stack", None)
    if ctx_stack:
        return ctx_stack[-1]
    if has_app_context():
        return getattr(g, "identity", None)
    return None


_CONTEXT_LOCAL = threading.local()


@contextmanager
def use_identity(identity: dict | None):
    """在后台 worker 线程里临时绑定提交者的身份与权限快照。"""
    stack = getattr(_CONTEXT_LOCAL, "stack", None)
    if stack is None:
        stack = []
        _CONTEXT_LOCAL.stack = stack
    stack.append(identity)
    try:
        yield
    finally:
        stack.pop()
        if not stack:
            _CONTEXT_LOCAL.cache = {}


def _cache_scope_value() -> dict:
    """请求或模拟身份作用域内共享账号表/范围缓存，消除 N+1 SQLite 查询。"""
    if has_app_context() and has_request_context() and not getattr(_CONTEXT_LOCAL, "stack", None):
        store = getattr(g, "_access_scope_cache", None)
        if store is None:
            store = {}
            g._access_scope_cache = store
        return store
    store = getattr(_CONTEXT_LOCAL, "cache", None)
    if store is None:
        store = {}
        _CONTEXT_LOCAL.cache = store
    return store


def scope_entries() -> list[str]:
    """当前身份的账号范围；是否不受限必须结合角色显式判断。"""
    identity = current_identity()
    if not identity:
        return []
    return [
        str(value).strip()
        for value in runtime_config.scope_filter(identity)
        if str(value).strip()
    ]


def unrestricted() -> bool:
    """True 表示可以访问全部账号。"""
    identity = current_identity()
    if identity is None:
        return True
    return runtime_config.scope_is_unrestricted(identity)


def has_permission(permission: str) -> bool:
    """权限点判断；未启用鉴权时一律放行。"""
    identity = current_identity()
    if identity is None:
        return True
    return runtime_config.has_permission(identity, permission)


def has_any_permission(*permissions: str) -> bool:
    """当前身份是否拥有任一权限；未启用鉴权时保持本机模式兼容。"""
    identity = current_identity()
    if identity is None:
        return True
    return any(runtime_config.has_permission(identity, item) for item in permissions)


def current_actor(default: str = "system") -> str:
    """返回审计使用的稳定操作人字符串。"""
    identity = current_identity()
    if not identity:
        return default
    return str(identity.get("user") or default)


def forbidden(message: str = "无权访问该资源"):
    """统一的 403 响应。"""
    return jsonify({"code": 403, "msg": message, "data": None}), 403


def require_permission(permission: str, message: str = "") -> Any:
    """缺少权限点时返回 403 响应；有权限时返回 None。"""
    if has_permission(permission):
        return None
    return forbidden(message or f"当前身份没有「{permission}」权限")


def require_any_permission(*permissions: str, message: str = "") -> Any:
    """缺少一组备选权限时返回 403。"""
    if has_any_permission(*permissions):
        return None
    return forbidden(message or "当前身份没有该接口所需权限")


UNMAPPED_PERMISSION = "__unmapped__"


def canonical_api_path(path: str) -> str:
    """把 /v2 兼容别名归一化到 /api/v2，授权只看这一份路径。"""
    parsed = urlsplit(str(path or ""))
    normalized = unquote(parsed.path or "")
    if normalized == "/v2" or normalized.startswith("/v2/"):
        normalized = "/api" + normalized
    if len(normalized) > 1:
        normalized = normalized.rstrip("/")
    return normalized or "/"


def _matches(path: str, prefix: str) -> bool:
    if prefix.endswith("/"):
        return path.startswith(prefix)
    return path == prefix or path.startswith(prefix + "/")


# 路由授权以“方法 + 规范路径 + 任一允许权限”表达。所有受保护路由都必须命中；
# 未命中时启用 Token 的环境直接失败关闭。空元组表示只要求有效身份。
_ALL_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_CONTENT_READERS = (
    runtime_config.PERM_CONTENT_EDIT,
    runtime_config.PERM_REVIEW_DECIDE,
    runtime_config.PERM_PUBLISH_EXECUTE,
)
_CONTENT_OPERATORS = (
    runtime_config.PERM_CONTENT_EDIT,
    runtime_config.PERM_PUBLISH_EXECUTE,
)
_MATERIAL_READERS = (
    runtime_config.PERM_CONTENT_EDIT,
    runtime_config.PERM_MATERIAL_WRITE,
    runtime_config.PERM_REVIEW_DECIDE,
    runtime_config.PERM_PUBLISH_EXECUTE,
)
_TASK_OPERATORS = (
    runtime_config.PERM_CONTENT_EDIT,
    runtime_config.PERM_MATERIAL_WRITE,
    runtime_config.PERM_REVIEW_DECIDE,
    runtime_config.PERM_PUBLISH_EXECUTE,
    runtime_config.PERM_MESSAGE_OPERATE,
    runtime_config.PERM_ACCOUNT_MANAGE,
    runtime_config.PERM_TEAM_MANAGE,
)

_ROUTE_POLICIES: tuple[tuple[frozenset[str], tuple[str, ...], tuple[str, ...]], ...] = (
    # 身份发现与不含业务数据的运行时摘要。
    (frozenset({"GET"}), (
        "/api/v2/session", "/auth/check", "/client-id",
        "/openapi.json", "/api/v2/runtime/status",
    ), ()),
    # 未登录时也必须能读取登录配置和提交登录；退出和改密只要求有效身份。
    (_ALL_METHODS, (
        "/api/v2/auth/config", "/api/v2/auth/login",
        "/api/v2/auth/mfa/verify",
        "/api/v2/auth/logout", "/api/v2/auth/password",
        "/api/v2/auth/mfa/setup", "/api/v2/auth/mfa/confirm",
        "/api/v2/auth/mfa/disable",
        "/api/v2/auth/unlock", "/api/v2/auth/refresh",
    ), ()),
    (frozenset({"GET"}), ("/api/v2/platforms",), ()),
    (frozenset({"GET"}), ("/api/v2/auth/status",), (runtime_config.PERM_TEAM_MANAGE,)),

    # 实名用户管理仅管理员。
    (_ALL_METHODS, ("/api/v2/users",), (runtime_config.PERM_TEAM_MANAGE,)),

    # 账号管理面仅管理员；发布/私信所需的脱敏账号目录另行放行。
    (frozenset({"GET"}), ("/api/v2/audit/logs",), (runtime_config.PERM_AUDIT_READ,)),
    (frozenset({"GET"}), ("/api/v2/auth-sessions",), (runtime_config.PERM_ACCOUNT_MANAGE,)),
    (_ALL_METHODS, (
        "/api/v2/accounts", "/api/v2/credentials", "/api/v2/tencent",
        "/accounts/slots", "/interactiveLogin", "/login", "/loginPrepare",
        "/loginVerify", "/uploadCookie", "/downloadCookie", "/deleteAccount",
        "/getValidAccounts", "/patrol", "/updateUserinfo",
        "/api/v2/douyin/official",
        "/api/v2/tasks/accounts", "/api/v2/publish-checks",
    ), (runtime_config.PERM_ACCOUNT_MANAGE,)),
    (frozenset({"GET"}), ("/getAccounts", "/account-status"), (
        runtime_config.PERM_CONTENT_EDIT,
        runtime_config.PERM_PUBLISH_EXECUTE,
        runtime_config.PERM_MESSAGE_OPERATE,
        runtime_config.PERM_ACCOUNT_MANAGE,
    )),

    # 团队运维与审计。
    (frozenset({"GET"}), ("/api/v2/rbac/status",), (runtime_config.PERM_TEAM_MANAGE,)),
    (_ALL_METHODS, (
        "/api/v2/executors", "/api/v2/migrations", "/api/v2/selectors",
        "/api/v2/proxy-pool", "/api/v2/proxy-risks", "/api/v2/webhooks",
        "/api/v2/maintenance", "/api/v2/storage", "/api/v2/system/health",
        "/api/v2/serial/status", "/api/v2/fingerprint/probe", "/notify",
        "/api/metrics", "/api/v2/keeper",
    ), (runtime_config.PERM_TEAM_MANAGE,)),

    # 私信/评论。DM 媒体也归这里，不能借用素材读取权限。
    (_ALL_METHODS, (
        "/dm", "/messages", "/message-templates", "/comments",
        "/api/v2/tasks/dm", "/api/v2/tasks/comments",
        # 内嵌浏览器窗口（在页面里看/操作平台官方私信页）
        "/api/v2/console",
    ), (runtime_config.PERM_MESSAGE_OPERATE,)),

    # P0 collaboration surfaces: lead ownership and the shared work queue.
    (_ALL_METHODS, ("/api/v2/leads",), (runtime_config.PERM_MESSAGE_OPERATE,)),
    (_ALL_METHODS, ("/api/v2/workspace",), _TASK_OPERATORS),

    # 审核决定与专用审核 DTO。
    (_ALL_METHODS, ("/review",), (runtime_config.PERM_REVIEW_DECIDE,)),

    # 内容读取。reviewer 只能看到被审核任务引用的内容，由业务函数再过滤。
    (frozenset({"GET"}), (
        "/api/v2/contents", "/api/v2/posts", "/ai/status",
        "/api/v2/knowledge", "/api/v2/topics", "/api/v2/campaigns",
        "/api/v2/insights/recommendations",
    ), _CONTENT_READERS),
    # 平台话题联想和 AI 内容包状态属于内容生产/发布工具，审核角色只读审核。
    (frozenset({"GET"}), (
        "/douyin/topic-suggest", "/ai/pack/status", "/api/v2/ai/usage",
    ), _CONTENT_OPERATORS),
    (frozenset({"GET"}), (
        "/getFiles", "/getFile", "/download", "/materials",
        "/material-status",
    ), _MATERIAL_READERS),

    # 素材搜索中台（/hub/*）：读取接口归素材读取权限，搜索与下载归 material.write。
    (frozenset({"GET"}), (
        "/hub/platforms", "/hub/items",
    ), _MATERIAL_READERS),
    (frozenset({"POST", "PUT", "PATCH", "DELETE"}), (
        "/hub/search", "/hub/download",
    ), (runtime_config.PERM_MATERIAL_WRITE,)),

    # 内容编辑、AI 写作和平台文案辅助。
    (frozenset({"POST", "PUT", "PATCH", "DELETE"}), (
        "/api/v2/contents", "/api/v2/posts", "/api/v2/ai", "/ai/",
        "/api/v2/knowledge", "/api/v2/topics",
    ), (runtime_config.PERM_CONTENT_EDIT,)),
    (frozenset({"POST", "PUT", "PATCH", "DELETE"}), (
        "/compliance", "/douyin/topic-suggest",
    ), _CONTENT_OPERATORS),

    # 素材写操作只由 material.write 控制；发布者只能读取和使用素材。
    (frozenset({"POST", "PUT", "PATCH", "DELETE"}), (
        "/materials", "/media", "/upload", "/uploadSave", "/deleteFile",
    ), (runtime_config.PERM_MATERIAL_WRITE,)),

    # 发布、排期、统计和开放 API。
    (_ALL_METHODS, (
        "/publish", "/postVideo", "/postVideoBatch", "/open",
        "/schedule", "/api/v2/schedule", "/local/publish", "/stats",
        "/api/v2/stats", "/api/v2/jobs", "/jobs", "/publish-records",
        "/api/v2/dashboard", "/api/v2/roi", "/api/v2/publish",
        "/api/v2/campaigns",
        "/report/weekly", "/verify",
    ), (runtime_config.PERM_PUBLISH_EXECUTE,)),

    # 异步任务本身由所属人隔离；路由层只要求拥有一个生产业务权限。
    (_ALL_METHODS, ("/api/v2/tasks",), _TASK_OPERATORS),
    (frozenset({"GET"}), ("/todo/summary",), _TASK_OPERATORS),
)

def permissions_for_request(method: str, path: str) -> tuple[str, ...]:
    """返回接口允许的任一权限；空元组表示有效身份即可，哨兵表示未登记。"""
    method = str(method or "").upper()
    path = canonical_api_path(path)
    if path == "/dm/inbound":
        return ()
    if method == "HEAD":
        method = "GET"
    if method == "POST" and path == "/open/v1/contents":
        return (runtime_config.PERM_CONTENT_EDIT,)
    if method == "GET" and re.fullmatch(r"/api/v2/accounts/(?:\d+)", path):
        return (
            runtime_config.PERM_CONTENT_EDIT,
            runtime_config.PERM_PUBLISH_EXECUTE,
            runtime_config.PERM_MESSAGE_OPERATE,
            runtime_config.PERM_ACCOUNT_MANAGE,
        )
    if method == "GET" and path == "/api/v2/accounts":
        return (
            runtime_config.PERM_CONTENT_EDIT,
            runtime_config.PERM_PUBLISH_EXECUTE,
            runtime_config.PERM_MESSAGE_OPERATE,
            runtime_config.PERM_ACCOUNT_MANAGE,
        )
    for methods, prefixes, permissions in _ROUTE_POLICIES:
        if method not in methods:
            continue
        if any(_matches(path, prefix) for prefix in prefixes):
            return permissions
    return (UNMAPPED_PERMISSION,)


def permission_for_request(method: str, path: str) -> str | None:
    """兼容旧调用：返回首个权限；无额外权限返回 None。"""
    permissions = permissions_for_request(method, path)
    return permissions[0] if permissions else None


def authorize_request(method: str, path: str) -> Any:
    """集中执行路由授权；本机无 Token 模式保持旧行为。"""
    permissions = permissions_for_request(method, path)
    if permissions == (UNMAPPED_PERMISSION,):
        identity = current_identity()
        auth_required = bool(
            runtime_config.ACCESS_TOKEN
            or runtime_config.TOKENS_FILE
            or runtime_config.PERSONAL_AUTH
        )
        if auth_required and identity is not None:
            return forbidden("该接口尚未登记权限策略，已按失败关闭拒绝")
        return None
    if not permissions:
        return None
    return require_any_permission(
        *permissions,
        message="当前身份没有该接口所需权限：" + ", ".join(permissions),
    )


# ---------------------------------------------------------------- 账号范围

# 账号表所在根目录。默认用 ``conf.BASE_DIR``；后端启动时会改成自己的
# ``BASE_DIR``（测试里两者可能被替换成不同目录，必须指向同一个库）。
_BASE_DIR_PROVIDER = None


def bind_base_dir(provider) -> None:
    """绑定账号表根目录的解析函数（后端在启动时调用）。

    用函数而不是值，是为了让测试里 ``monkeypatch.setattr(be, "BASE_DIR", tmp)``
    之后仍然指向同一个临时数据库——否则 scope 判定和路由读的是两个不同的库。
    """
    global _BASE_DIR_PROVIDER
    _BASE_DIR_PROVIDER = provider


def _base_dir() -> Path:
    if _BASE_DIR_PROVIDER is not None:
        try:
            return Path(_BASE_DIR_PROVIDER())
        except Exception:
            pass
    return Path(conf.BASE_DIR)


def _account_table() -> list[dict]:
    """账号表的最小视图：id / 平台 / 名称 / Cookie 文件名（请求内缓存）。"""
    cache = _cache_scope_value()
    base = _base_dir()
    if cache.get("base") != base:
        cache.clear()
        cache["base"] = base
    if "account_table" in cache:
        return cache["account_table"]
    path = base / "db" / "database.db"
    if not path.is_file():
        return []
    try:
        with connect(path, timeout=10) as conn:
            rows = conn.execute(
                "SELECT id, type, userName, filePath FROM user_info ORDER BY id"
            ).fetchall()
    except Exception:
        return []
    result = [dict(row) for row in rows]
    cache["account_table"] = result
    return result


def _allowed() -> tuple[set[str], set[str], set[str]] | None:
    """解析当前令牌可访问的账号标识集合。

    返回 ``(账号 id, 账号名, Cookie 文件名)`` 三个集合；``None`` 表示不限制。
    令牌里的 scope 可以写账号 id，也可以写账号名或 Cookie 文件名，这里统一
    展开成三套标识，便于按任意一种标识过滤数据。
    """
    cache = _cache_scope_value()
    if "allowed" in cache:
        return cache["allowed"]
    value = _compute_allowed()
    cache["allowed"] = value
    return value


def _compute_allowed():
    identity = current_identity()
    if identity is None:
        return None
    if runtime_config.scope_is_unrestricted(identity):
        return None
    scope = scope_entries()
    if not scope:
        return set(), set(), set()
    ids = set(scope)
    names = set(scope)
    files = set(scope)
    for row in _account_table():
        row_id = str(row.get("id") or "")
        row_name = str(row.get("userName") or "").strip()
        row_file = str(row.get("filePath") or "").strip()
        matched = (
            (row_id and row_id in scope)
            or (row_name and row_name in scope)
            or (row_file and (row_file in scope or Path(row_file).name in scope))
        )
        if not matched:
            continue
        if row_id:
            ids.add(row_id)
        if row_name:
            names.add(row_name)
        if row_file:
            files.add(row_file)
            files.add(Path(row_file).name)
    return ids, names, files


def account_exists(account_id: Any) -> bool:
    """账号是否真实存在（不区分是否在范围内）。"""
    try:
        value = int(account_id)
    except (TypeError, ValueError):
        return False
    return any(int(row.get("id") or 0) == value for row in _account_table())


def account_in_scope(
    account_id: Any = None,
    account_name: str = "",
    cookie_file: str = "",
) -> bool:
    """账号是否在当前令牌的范围内。"""
    identity = current_identity()
    if identity is None:
        return True
    if runtime_config.scope_is_unrestricted(identity):
        return True
    scope = scope_entries()
    if not scope:
        return False
    if runtime_config.in_scope(
        identity,
        account_id="" if account_id is None else account_id,
        account_name=account_name or "",
    ):
        return True
    allowed = _allowed()
    if allowed is None:
        return True
    ids, names, files = allowed
    if account_id is not None and str(account_id) in ids:
        return True
    if account_name and str(account_name).strip() in names:
        return True
    if cookie_file:
        value = str(cookie_file).strip()
        if value in files or Path(value).name in files:
            return True
    return False


def _candidates(row: Any) -> tuple[set[str], set[str], set[str]]:
    """从一行数据里抽出账号 id / 账号名 / Cookie 文件名候选。"""
    ids: set[str] = set()
    names: set[str] = set()
    files: set[str] = set()
    if not isinstance(row, dict):
        return ids, names, files
    for key in _ID_KEYS:
        value = row.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, str)) and str(value) != "":
            ids.add(str(value))
    for key in _NAME_KEYS:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            names.add(value.strip())
    for key in _FILE_KEYS:
        value = row.get(key)
        if isinstance(value, dict):
            value = value.get("name")
        if isinstance(value, str) and value.strip():
            files.add(value.strip())
            files.add(Path(value).name)
    return ids, names, files


def filter_rows_by_scope(rows: Iterable[Any]) -> list[Any]:
    """按账号范围过滤一批数据行。"""
    allowed = _allowed()
    if allowed is None:
        return list(rows)
    ids, names, files = allowed
    result = []
    for row in rows or []:
        row_ids, row_names, row_files = _candidates(row)
        if (row_ids & ids) or (row_names & names) or (row_files & files):
            result.append(row)
    return result


def filter_accounts(rows: Iterable[Any]) -> list[Any]:
    """按账号范围过滤账号列表（账号管理接口用）。"""
    return filter_rows_by_scope(rows)


def filter_legacy_rows(rows: Iterable[Any]) -> list[Any]:
    """按账号范围过滤老接口的 5 列账号行。

    老结构是 ``[id, type, filePath, userName, status]`` 的列表，不是字典。
    """
    allowed = _allowed()
    if allowed is None:
        return list(rows)
    ids, names, files = allowed
    result = []
    for row in rows or []:
        try:
            account_id = str(row[0])
            cookie_file = str(row[2] or "")
            account_name = str(row[3] or "").strip()
        except (TypeError, IndexError):
            continue
        candidates = {account_id, account_name, cookie_file}
        if cookie_file:
            candidates.add(Path(cookie_file).name)
        if candidates & (ids | names | files):
            result.append(row)
    return result


def filter_auth_sessions(rows: Iterable[Any]) -> list[Any]:
    """按账号范围过滤授权会话。

    会话行里的 ``id`` 是会话主键而不是账号 id，所以不能直接用
    :func:`filter_rows_by_scope`（它会把会话 id 当成账号 id 比对）。
    """
    allowed = _allowed()
    if allowed is None:
        return list(rows)
    ids, names, files = allowed
    result = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        account_id = str(row.get("account_id") or "").strip()
        account_name = str(row.get("account_name") or "").strip()
        cookie_file = str(row.get("cookie_name") or "").strip()
        candidates = {account_id, account_name, cookie_file}
        if cookie_file:
            candidates.add(Path(cookie_file).name)
        if candidates & (ids | names | files):
            result.append(row)
    return result


def filter_publish_items(rows: Iterable[Any]) -> list[Any]:
    """按账号范围过滤发布子任务（``publish_items``）。

    子任务行里的 ``id`` 是子任务主键，不是账号 id——不能直接用
    :func:`filter_rows_by_scope`，否则子任务 id 恰好等于某个范围外账号 id
    时会造成误放行。
    """
    allowed = _allowed()
    if allowed is None:
        return list(rows)
    ids, names, files = allowed
    result = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        account_id = str(row.get("account_id") or "").strip()
        account_name = str(row.get("account_name") or "").strip()
        cookie_file = str(row.get("cookie") or "").strip()
        candidates = {account_id, account_name, cookie_file}
        if cookie_file:
            candidates.add(Path(cookie_file).name)
        if candidates & (ids | names | files):
            result.append(row)
    return result


# ---------------------------------------------------------------- 私信侧

def allowed_account_names() -> set[str] | None:
    """令牌可访问的账号名集合；``None`` 表示不限制。"""
    allowed = _allowed()
    if allowed is None:
        return None
    return allowed[1]


def filter_account_pairs(
    pairs: Iterable[tuple[str, str]],
) -> list[tuple[str, str]]:
    """按账号范围过滤私信侧的 ``(平台, 账号名)`` 组合。"""
    names = allowed_account_names()
    if names is None:
        return list(pairs)
    return [
        pair for pair in pairs or []
        if str(pair[1] or "").strip() in names
    ]


def dm_account_in_scope(platform: str, account: str) -> bool:
    """私信侧的账号是否在令牌范围内。"""
    identity = current_identity()
    if identity is None:
        return True
    if runtime_config.scope_is_unrestricted(identity):
        return True
    scope = scope_entries()
    if not scope:
        return False
    name = str(account or "").strip()
    if not name:
        return False
    if runtime_config.in_scope(identity, account_name=name):
        return True
    names = allowed_account_names()
    if names is None:
        return True
    return name in names


# ---------------------------------------------------------------- 发布任务

def _resolve_account_refs(refs: Sequence[Any]) -> list[dict]:
    """把账号引用（id / 账号名 / Cookie 文件名）还原成账号行。"""
    table = _account_table()
    resolved: list[dict] = []
    for ref in refs or []:
        value = str(ref or "").strip()
        if not value:
            continue
        for row in table:
            row_id = str(row.get("id") or "")
            row_name = str(row.get("userName") or "").strip()
            row_file = str(row.get("filePath") or "").strip()
            if (
                (row_id and row_id == value)
                or (row_name and row_name == value)
                or (row_file and (row_file == value or Path(row_file).name == value))
            ):
                if row not in resolved:
                    resolved.append(row)
                break
    return resolved


def out_of_scope_account_refs(refs: Sequence[Any]) -> list[str]:
    """Return account references that are unknown or outside the token scope（单次内存索引 O(1)）。"""
    if unrestricted():
        return []
    if isinstance(refs, str):
        text = refs.strip()
        if text.startswith('['):
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                parsed = []
            refs = parsed if isinstance(parsed, list) else []
        else:
            refs = [part.strip() for part in text.replace('，', ',').split(',')]
    index: dict[str, dict] = {}
    for row in _account_table():
        row_id = str(row.get('id') or '')
        row_name = str(row.get('userName') or '').strip()
        row_file = str(row.get('filePath') or '').strip()
        for key in (row_id, row_name, row_file, Path(row_file).name if row_file else ''):
            if key and key not in index:
                index[key] = row
    allowed = _allowed()
    unrestricted_scope = allowed is None
    ids, names, files = allowed if allowed is not None else (set(), set(), set())
    outside: list[str] = []
    for ref in refs or []:
        value = str(ref or '').strip()
        if not value:
            continue
        target = index.get(value)
        ok = False
        if target is not None:
            if unrestricted_scope:
                ok = True
            else:
                row_id = str(target.get('id') or '')
                row_name = str(target.get('userName') or '').strip()
                row_file = str(target.get('filePath') or '').strip()
                ok = (
                    (row_id and row_id in ids)
                    or (row_name and row_name in names)
                    or (row_file and (row_file in files or Path(row_file).name in files))
                )
        if not ok and value not in outside:
            outside.append(value)
    return outside


def _job_refs(row: Any) -> list[str]:
    """发布任务 / 发布记录里记的账号引用。"""
    if not isinstance(row, dict):
        return []
    raw = row.get("account_list")
    if raw in (None, ""):
        raw = row.get("accounts")
    if raw in (None, ""):
        raw = row.get("account")
    if raw in (None, ""):
        return []
    if isinstance(raw, (list, tuple, set)):
        return [str(item).strip() for item in raw if str(item).strip()]
    text = str(raw).strip()
    if text.startswith("["):
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            payload = []
        if isinstance(payload, list):
            return [str(item).strip() for item in payload if str(item).strip()]
    return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]


def filter_jobs(rows: Iterable[Any]) -> list[Any]:
    """按账号范围过滤发布任务 / 发布记录。

    一个任务可能同时包含范围内外的账号：只要有一个账号越界，整个任务就不
    展示——否则会把别人的账号名和素材一起泄露出去。
    """
    allowed = _allowed()
    if allowed is None:
        return list(rows)
    ids, names, files = allowed
    result = []
    for row in rows or []:
        refs = _job_refs(row)
        if not refs:
            result.append(row)
            continue
        targets = _resolve_account_refs(refs)
        if not targets:
            # 账号已被删除：范围外的账号同样不可见。
            continue
        ok = True
        for target in targets:
            target_ids = {str(target.get("id") or "")}
            target_names = {str(target.get("userName") or "").strip()}
            target_files = {str(target.get("filePath") or "").strip()}
            if target_files:
                target_files.add(Path(str(target["filePath"])).name)
            if not (
                (target_ids & ids)
                or (target_names & names)
                or (target_files & files)
            ):
                ok = False
                break
        if ok:
            result.append(row)
    return result


def job_in_scope(row: Any) -> bool:
    """单个发布任务 / 发布记录是否完全落在账号范围内。"""
    return bool(filter_jobs([row]))
