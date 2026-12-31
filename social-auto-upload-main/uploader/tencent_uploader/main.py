# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import base64
import inspect
import os
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin

from patchright.async_api import Page
from patchright.async_api import Playwright
from patchright.async_api import async_playwright

from conf import BASE_DIR, DEBUG_MODE, LOCAL_CHROME_HEADLESS, LOCAL_CHROME_PATH
from uploader.base_video import BaseVideoUploader
from utils.account_fingerprint import (
    context_options as fingerprint_context_options,
    fingerprint_for_storage,
    legacy_linux_fingerprint,
)
from utils.base_social_media import set_init_script
from utils.errors import AuthExpiredError, ResourceMissingError
from utils.account_browser import (
    open_persistent_account_context,
    save_account_storage_state,
)
from utils.account_environment import (
    account_id_for_cookie,
)
from utils.log import tencent_logger

TENCENT_LOGIN_URL = "https://channels.weixin.qq.com"
TENCENT_HOME_URL = "https://channels.weixin.qq.com/platform"
TENCENT_UPLOAD_URL = "https://channels.weixin.qq.com/platform/post/create"
TENCENT_NOTE_UPLOAD_URL = "https://channels.weixin.qq.com/platform/post/finderNewLifeCreate"
TENCENT_MANAGE_URL = "https://channels.weixin.qq.com/platform/post/list"
TENCENT_POST_LIST_API = (
    "https://channels.weixin.qq.com/micro/interaction/cgi-bin/"
    "mmfinderassistant-bin/post/post_list"
)
TENCENT_PUBLISH_STRATEGY_IMMEDIATE = "immediate"
TENCENT_PUBLISH_STRATEGY_SCHEDULED = "scheduled"


def _walk_dicts(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def _first_post_value(item: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = item.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return ""


def _nested_post_title(value) -> str:
    """Read the title fields used by the current Channels post-list payload.

    The response stores the visible title under ``desc.shortTitle`` (a list of
    objects) and the complete caption under ``desc.description``.  Looking only
    at top-level text fields makes a successful submission look missing.
    """
    if isinstance(value, (str, int)) and str(value).strip():
        return str(value).strip()
    if isinstance(value, dict):
        for key in ("shortTitle", "title", "description", "desc"):
            if key not in value:
                continue
            found = _nested_post_title(value.get(key))
            if found:
                return found
    if isinstance(value, list):
        for child in value:
            found = _nested_post_title(child)
            if found:
                return found
    return ""


def extract_tencent_posts(payload) -> list[dict]:
    """Normalize post-list response records used for publish verification."""
    posts = []
    seen = set()
    for item in _walk_dicts(payload):
        post_id = _first_post_value(
            item, ("objectId", "postId", "feedId", "exportId", "finderPostId", "id"),
        )
        title = _first_post_value(
            item,
            ("title", "postTitle", "objectTitle", "objectDesc", "content", "feedDesc"),
        ) or _nested_post_title(item.get("desc"))
        if not post_id or not title:
            continue
        marker = (post_id, title[:160])
        if marker in seen:
            continue
        seen.add(marker)
        posts.append({
            "post_id": post_id,
            "title": title,
            "raw_status": _first_post_value(
                item,
                ("auditStatus", "postStatus", "displayStatus", "status", "state", "visibleStatus"),
            ),
            "publish_time": _first_post_value(
                item, ("publishTime", "createTime", "createdAt", "postTime", "timestamp"),
            ),
        })
    return posts


def tencent_post_state(raw_status: str) -> str:
    """Translate the platform list status into a stable publish state."""
    value = str(raw_status or "").strip().lower()
    if not value:
        return "unknown"
    # The current post_list response uses numeric status codes.  Status 1 is
    # the normal published state used by the account's public work list.
    if value == "1":
        return "published"
    if any(marker in value for marker in (
        "removed", "withdrawn", "deleted", "offline", "下架", "撤回", "删除", "不可见",
    )):
        return "removed"
    if any(marker in value for marker in (
        "failed", "reject", "notpass", "notfound", "not_found", "violation",
        "失败", "驳回", "未通过", "找不到",
    )):
        return "failed"
    if any(marker in value for marker in ("draft", "草稿")):
        return "draft"
    if any(marker in value for marker in ("scheduled", "schedule", "预约", "定时待发")):
        return "scheduled"
    if any(marker in value for marker in ("transcod", "processing", "转码")):
        return "transcoding"
    if any(marker in value for marker in ("upload", "pend", "wait", "上传中", "等待")):
        return "uploading"
    if any(marker in value for marker in ("review", "audit", "check", "审核", "复核")):
        return "review"
    if any(marker in value for marker in ("success", "publish", "online", "normal", "visible", "已发表", "发布成功", "正常", "公开")):
        return "published"
    return "unknown"


def _title_key(text: str) -> str:
    """标题归一化：去掉空格、连字符、标点后再比较。

    视频号会把短标题里的分隔符吃掉（"测试发布-可删除-1130" → "测试发布可删除1130"），
    按原样比较永远匹配不上，于是"已经发成功"被误判成 notfound，重试后重复发布。
    """
    return re.sub(r"[\s\-_·,，。.、:：;；!！?？|/\\()（）\[\]【】\"'“”‘’]+", "", str(text or "")).lower()


def match_tencent_post(payloads: list, title: str, not_before=None) -> dict | None:
    from utils.publish_window import candidate_in_window
    wanted = _title_key(title)
    if not wanted:
        return None
    candidates = []
    for payload in payloads:
        candidates.extend(extract_tencent_posts(payload))
    exact = []
    partial = []
    for item in candidates:
        if not candidate_in_window(item, not_before):
            continue
        normalized = _title_key(item.get("title") or "")
        if not normalized:
            continue
        if normalized == wanted:
            exact.append(item)
        elif wanted in normalized or normalized in wanted:
            partial.append(item)
    selected = (exact or partial or [None])[0]
    if not selected:
        return None
    return {**selected, "state": tencent_post_state(selected.get("raw_status") or "")}

# 视频号的 Cookie 目录必须在任何写文件动作之前建好。
# 原先这段在 uploader/tencent_uploader/__init__.py 里（import 子模块之前执行），
# 挪到这里后 __init__.py 就能保持"import 在文件顶部"的规范。
# 用 parents=True + exist_ok=True，重复调用安全。
Path(BASE_DIR / "cookies" / "tencent_uploader").mkdir(parents=True, exist_ok=True)


def _msg(emoji: str, text: str) -> str:
    return f"{emoji} {text}"


def _resolve_account_file(account_file: str | Path) -> str:
    path = Path(account_file).expanduser()
    if path.is_absolute():
        resolved = path
    elif len(path.parts) == 1:
        resolved = (Path(BASE_DIR) / "cookies" / "tencent_uploader" / path).resolve()
    else:
        resolved = path.resolve()
    # 账号库里记的是种子名（<hash>.json），磁盘上实际是加密的 <hash>.enc。
    # 只按名字判存在会让发布直接报"cookie文件不存在"——统一解析到真实文件，
    # 下游 open_persistent_account_context / cookie_auth 认识这种加密凭据。
    if not resolved.exists():
        try:
            from utils.credential_crypto import resolve_credential_path

            actual = resolve_credential_path(resolved)
            if actual is not None:
                return str(actual)
        except Exception:
            pass
    return str(resolved)


def _fingerprint_for_account(account_file: str | Path) -> dict:
    fingerprint = fingerprint_for_storage(account_file)
    if fingerprint is None:
        fingerprint = legacy_linux_fingerprint()
    return fingerprint


def _storage_context_kwargs(account_file: str | Path, fingerprint: dict) -> dict:
    """Replay a Tencent account with the same device profile used to log in."""
    return {
        "storage_state": account_file,
        **fingerprint_context_options(fingerprint),
    }


async def _open_account_context(playwright: Playwright, account_file: str | Path,
                                fingerprint: dict, headless: bool):
    """Open the account's persistent Chromium profile and optional proxy."""
    resolved = _resolve_account_file(account_file)
    account_id = account_id_for_cookie(resolved)
    options = _build_launch_kwargs(headless=headless)
    context = await open_persistent_account_context(
        playwright,
        resolved,
        account_id=account_id,
        fingerprint=fingerprint,
        headless=headless,
        channel=str(options.get("channel") or "chromium"),
        executable_path=str(options.get("executable_path") or ""),
    )
    return await set_init_script(context)


async def _emit_qrcode_callback(qrcode_callback, payload: dict):
    if not qrcode_callback:
        return

    callback_result = qrcode_callback(payload)
    if inspect.isawaitable(callback_result):
        await callback_result


def _build_login_result(
    success: bool,
    status: str,
    message: str,
    account_file: str,
    qrcode: dict | None = None,
    current_url: str = "",
) -> dict:
    return {
        "success": success,
        "status": status,
        "message": message,
        "account_file": str(account_file),
        "qrcode": qrcode,
        "current_url": current_url,
    }


def _build_launch_kwargs(headless: bool) -> dict:
    launch_kwargs = {"headless": headless}
    if LOCAL_CHROME_PATH:
        launch_kwargs["executable_path"] = LOCAL_CHROME_PATH
    else:
        launch_kwargs["channel"] = "chrome"
    return launch_kwargs


def _get_qrcode_utils():
    from utils.login_qrcode import build_login_qrcode_path
    from utils.login_qrcode import decode_qrcode_from_path
    from utils.login_qrcode import print_terminal_qrcode
    from utils.login_qrcode import remove_qrcode_file
    from utils.login_qrcode import save_data_url_image

    return {
        "build_login_qrcode_path": build_login_qrcode_path,
        "decode_qrcode_from_path": decode_qrcode_from_path,
        "print_terminal_qrcode": print_terminal_qrcode,
        "remove_qrcode_file": remove_qrcode_file,
        "save_data_url_image": save_data_url_image,
    }


def format_str_for_short_title(origin_title: str) -> str:
    allowed_special_chars = "《》“”:+?%°"
    filtered_chars = []
    for char in origin_title:
        if char.isalnum() or char in allowed_special_chars:
            filtered_chars.append(char)
        elif char in ",，":
            filtered_chars.append(" ")
    formatted_string = " ".join("".join(filtered_chars).split())

    # 视频号「短标题」要求 6~16 个字符/汉字。
    formatted_string = formatted_string.strip()
    if len(formatted_string) > 15:
        formatted_string = formatted_string[:15].strip()
    if len(formatted_string) < 6:
        filler = "精彩分享"
        formatted_string = (formatted_string + filler) if formatted_string else "精彩视频内容分享"

    return formatted_string


async def cookie_auth(account_file):
    account_file = _resolve_account_file(account_file)
    async with async_playwright() as playwright:
        context = None
        try:
            fingerprint = _fingerprint_for_account(account_file)
            context = await _open_account_context(
                playwright, account_file, fingerprint, True,
            )
            page = await context.new_page()
            await page.goto(TENCENT_UPLOAD_URL, wait_until="domcontentloaded")

            # cookie 失效时, 页面先停在 post/create, 随后由前端 JS 跳转到登录页;
            # 必须等待跳转完成再判断, 否则会误报"cookie 有效"
            try:
                await page.wait_for_url("**/login.html**", timeout=8000)
                tencent_logger.info(_msg("🥹", "cookie 已失效（页面跳转到登录页），得重新登录一下"))
                return False
            except Exception:
                pass  # 8 秒内未跳转, 大概率已登录

            # 双保险: 页面里出现微信扫码登录 iframe 也视为失效
            for fr in page.frames:
                if "open.weixin.qq.com/connect/qrconnect" in fr.url:
                    tencent_logger.info(_msg("🥹", "cookie 已失效（页面出现扫码登录框），得重新登录一下"))
                    return False

            tencent_logger.success(_msg("🥳", "cookie 有效"))
            return True
        except Exception as exc:
            tencent_logger.warning(_msg("😵", f"cookie 校验时出错，按失效处理: {exc}"))
            return False
        finally:
            if context is not None:
                await context.close()


async def _extract_tencent_qrcode_src(page: Page) -> str:
    if hasattr(page, "frame_locator"):
        try:
            iframe_locator = page.frame_locator('[src*="login-for-iframe"]')
            qr_code_img = iframe_locator.locator('div#app img.qrcode').first
            await qr_code_img.wait_for(state="visible", timeout=8000)
            src = await qr_code_img.get_attribute("src")
            if src and src.startswith("data:image/"):
                return src
        except Exception:
            pass

    # 2026 新版登录页: 二维码在 open.weixin.qq.com/connect/qrconnect 的 iframe 里,
    # img.qrcode 的 src 是相对路径(如 /connect/qrcode/xxxx), 需要下载后转成 data URL
    for frame in page.frames:
        if "open.weixin.qq.com/connect/qrconnect" not in frame.url:
            continue
        try:
            qr_img = frame.locator("img.qrcode").first
            await qr_img.wait_for(state="attached", timeout=15000)
            src = None
            for _ in range(20):
                src = await qr_img.get_attribute("src")
                if src:
                    break
                await page.wait_for_timeout(500)
            if not src:
                continue
            if src.startswith("data:image/"):
                return src
            abs_url = urljoin(frame.url, src)
            resp = await page.context.request.get(abs_url)
            if resp.ok:
                body = await resp.body()
                content_type = resp.headers.get("content-type", "image/png").split(";")[0]
                return f"data:{content_type};base64,{base64.b64encode(body).decode()}"
        except Exception:
            continue

    selector_candidates = [
        "div.login-qrcode-wrap img.qrcode",
        "div.qrcode-wrap img.qrcode",
        "img.qrcode",
        'img[src^="data:image/"]',
    ]
    for selector in selector_candidates:
        qr_code_img = page.locator(selector).first
        try:
            if not await qr_code_img.count() or not await qr_code_img.is_visible():
                continue
            src = await qr_code_img.get_attribute("src")
            if src and src.startswith("data:image/"):
                return src
        except Exception:
            continue

    raise RuntimeError("未获取到视频号登录二维码地址")


async def _save_tencent_qrcode(page: Page, account_file: str, previous_qrcode_path: Path | None = None, qrcode_callback=None) -> dict:
    qrcode_utils = _get_qrcode_utils()
    qrcode_src = await _extract_tencent_qrcode_src(page)
    qrcode_path = qrcode_utils["save_data_url_image"](
        qrcode_src,
        qrcode_utils["build_login_qrcode_path"](account_file, suffix="tencent_login_qrcode"),
    )
    if previous_qrcode_path and previous_qrcode_path != qrcode_path:
        if qrcode_utils["remove_qrcode_file"](previous_qrcode_path):
            tencent_logger.info(_msg("🧹", f"临时二维码文件已清理: {previous_qrcode_path}"))

    tencent_logger.info(_msg("🖼️", f"二维码已经准备好啦，已保存到: {qrcode_path}"))
    qrcode_content = qrcode_utils["decode_qrcode_from_path"](qrcode_path)
    if qrcode_content:
        qrcode_utils["print_terminal_qrcode"](qrcode_content, qrcode_path, "微信")
    else:
        tencent_logger.warning(
            _msg(
                "😵",
                f"没能从二维码图片里解析出可打印内容，所以这次没法在终端重绘二维码；请直接打开 {qrcode_path} 扫码",
            )
        )

    qrcode_info = {
        "image_path": str(qrcode_path),
        "image_data_url": qrcode_src,
    }
    await _emit_qrcode_callback(qrcode_callback, qrcode_info)
    return qrcode_info


async def _is_tencent_login_completed(page: Page) -> bool:
    # 登录态判定走远端适配包（P0-4）：平台改版后推 yaml 即可，不用发版。
    # 适配包不可用时回退到下面的硬编码，向后兼容。
    try:
        import selector_adapters as _ad
        if await _ad.publish_step_any_visible(page, "tencent", "login_marker"):
            return True
        if not (page.url.startswith(TENCENT_UPLOAD_URL) or page.url.startswith(TENCENT_MANAGE_URL)):
            return False
        if await _ad.publish_step_any_visible(page, "tencent", "qrcode_marker"):
            return False
        return True
    except Exception:
        pass

    publish_markers = [
        page.locator('div:has-text("发表视频")').first,
        page.locator('button:has-text("发表")').first,
        page.locator('button:has-text("保存草稿")').first,
    ]
    for marker in publish_markers:
        try:
            if await marker.count() and await marker.is_visible():
                return True
        except Exception:
            continue

    if not (page.url.startswith(TENCENT_UPLOAD_URL) or page.url.startswith(TENCENT_MANAGE_URL)):
        return False

    login_markers = [
        page.locator("div.login-qrcode-wrap").first,
        page.locator("div.qrcode-wrap").first,
        page.locator("img.qrcode").first,
        page.locator('span:has-text("微信扫码登录 视频号助手")').first,
    ]
    for marker in login_markers:
        try:
            if await marker.count() and await marker.is_visible():
                return False
        except Exception:
            continue

    return True


async def _is_tencent_qrcode_expired(page: Page) -> bool:
    tip_selectors = [
        'div.mask.show p.refresh-tip:has-text("二维码已过期，点击刷新")',
        'div.mask.show p.refresh-tip:has-text("网络不可用，点击刷新")',
        'p.refresh-tip:has-text("二维码已过期，点击刷新")',
        'p.refresh-tip:has-text("网络不可用，点击刷新")',
    ]
    for selector in tip_selectors:
        tip = page.locator(selector).first
        try:
            if await tip.count() and await tip.is_visible():
                return True
        except Exception:
            continue
    return False


async def _is_tencent_qrcode_scanned(page: Page) -> bool:
    scanned_tips = [
        'div.qr-tip div:has-text("已扫码")',
        'div.qr-tip div:has-text("需在手机上进行确认")',
    ]
    for selector in scanned_tips:
        tip = page.locator(selector).first
        try:
            if await tip.count() and await tip.is_visible():
                return True
        except Exception:
            continue
    return False


async def _refresh_tencent_qrcode(page: Page) -> None:
    visible_refresh_selectors = [
        "div.login-qrcode-wrap div.mask.show div.refresh-wrap",
        "div.login-qrcode-wrap div.mask.show .refresh-wrap",
    ]
    for selector in visible_refresh_selectors:
        refresh_wrap = page.locator(selector).first
        try:
            if not await refresh_wrap.count() or not await refresh_wrap.is_visible():
                continue
            await refresh_wrap.click()
            return
        except Exception:
            continue

    tip_selectors = [
        'div.mask.show p.refresh-tip:has-text("二维码已过期，点击刷新")',
        'div.mask.show p.refresh-tip:has-text("网络不可用，点击刷新")',
        'p.refresh-tip:has-text("二维码已过期，点击刷新")',
        'p.refresh-tip:has-text("网络不可用，点击刷新")',
    ]
    for selector in tip_selectors:
        tip = page.locator(selector).first
        try:
            if not await tip.count() or not await tip.is_visible():
                continue
            refresh_wrap = tip.locator("xpath=ancestor::div[contains(@class, 'refresh-wrap')]").first
            if await refresh_wrap.count():
                await refresh_wrap.click()
            else:
                await tip.click()
            return
        except Exception:
            continue

    fallback_refresh = page.locator("div.login-qrcode-wrap div.refresh-wrap").first
    if await fallback_refresh.count():
        await fallback_refresh.click()
        return

    raise RuntimeError("未找到可点击的视频号二维码刷新区域")


async def _wait_for_tencent_login(
    page: Page,
    account_file: str,
    qrcode_info: dict | None,
    qrcode_callback=None,
    poll_interval: int = 3,
    max_checks: int = 100,
) -> dict:
    qrcode_path = Path(qrcode_info["image_path"]) if qrcode_info else None
    scanned_logged = False
    for _ in range(max_checks):
        if await _is_tencent_login_completed(page):
            tencent_logger.info(_msg("🥳", f"扫码成功，已经跳转到登录后页面: {page.url}"))
            return _build_login_result(True, "success", "视频号扫码登录成功", account_file, qrcode_info, page.url)

        if not scanned_logged and await _is_tencent_qrcode_scanned(page):
            tencent_logger.info(_msg("📱", "已经扫码啦，还差手机端确认一下"))
            scanned_logged = True

        if await _is_tencent_qrcode_expired(page):
            tencent_logger.warning(_msg("😵", "二维码失效了，小人马上去刷新"))
            await _refresh_tencent_qrcode(page)
            await asyncio.sleep(1)
            try:
                qrcode_info = await _save_tencent_qrcode(
                    page,
                    account_file,
                    previous_qrcode_path=qrcode_path,
                    qrcode_callback=qrcode_callback,
                )
                qrcode_path = Path(qrcode_info["image_path"])
            except Exception as exc:
                tencent_logger.warning(_msg("⚠️", f"刷新后未能重新提取二维码({exc})，请直接在浏览器窗口中扫码"))

        await asyncio.sleep(poll_interval)

    return _build_login_result(False, "timeout", "等待视频号扫码登录超时", account_file, qrcode_info, page.url)


async def tencent_cookie_gen(
    account_file,
    qrcode_callback=None,
    poll_interval: int = 3,
    max_checks: int = 100,
    headless: bool = LOCAL_CHROME_HEADLESS,
):
    account_file = _resolve_account_file(account_file)
    Path(account_file).parent.mkdir(parents=True, exist_ok=True)
    qrcode_path = None
    qrcode_info = None
    result = _build_login_result(False, "failed", "视频号登录失败", account_file)

    async with async_playwright() as playwright:
        context = await _open_account_context(
            playwright,
            account_file,
            _fingerprint_for_account(account_file),
            headless,
        )
        try:
            page = await context.new_page()
            await page.goto(TENCENT_LOGIN_URL)
            try:
                qrcode_info = await _save_tencent_qrcode(page, account_file, qrcode_callback=qrcode_callback)
                qrcode_path = Path(qrcode_info["image_path"])
            except Exception as exc:
                tencent_logger.warning(
                    _msg("⚠️", f"提取二维码图片失败({exc})，请直接在弹出的浏览器窗口中扫码，登录流程不受影响")
                )
                qrcode_info = None
                qrcode_path = None
            tencent_logger.info(_msg("🧍", "请扫码，小人正在耐心等待登录完成"))
            result = await _wait_for_tencent_login(
                page,
                account_file,
                qrcode_info,
                qrcode_callback=qrcode_callback,
                poll_interval=poll_interval,
                max_checks=max_checks,
            )
            if result["success"]:
                await asyncio.sleep(2)
                await save_account_storage_state(context, account_file)
        except Exception as exc:
            result = _build_login_result(
                False,
                "failed",
                str(exc),
                account_file,
                current_url=page.url if "page" in locals() else "",
            )
        finally:
            qrcode_utils = _get_qrcode_utils()
            if qrcode_utils["remove_qrcode_file"](qrcode_path):
                tencent_logger.info(_msg("🧹", f"临时二维码文件已清理: {qrcode_path}"))
            if not result["success"]:
                tencent_logger.error(_msg("😢", f"登录失败: {result['message']}"))
            await context.close()
    if result["success"] and not await cookie_auth(account_file):
        result = _build_login_result(
            False,
            "cookie_invalid",
            "视频号扫码流程结束，但 cookie 校验失败",
            account_file,
            qrcode_info,
            result.get("current_url", ""),
        )
    return result


async def tencent_setup(
    account_file,
    handle=False,
    return_detail=False,
    qrcode_callback=None,
    headless: bool = LOCAL_CHROME_HEADLESS,
):
    account_file = _resolve_account_file(account_file)
    if not os.path.exists(account_file) or not await cookie_auth(account_file):
        if not handle:
            result = _build_login_result(False, "cookie_invalid", "cookie文件不存在或已失效", account_file)
            return result if return_detail else False

        tencent_logger.info(_msg("🥹", "cookie 失效了，准备打开浏览器重新登录"))
        result = await tencent_cookie_gen(account_file, qrcode_callback=qrcode_callback, headless=headless)
        return result if return_detail else result["success"]

    result = _build_login_result(True, "cookie_valid", "cookie有效", account_file)
    return result if return_detail else True


async def get_tencent_cookie(account_file, qrcode_callback=None, headless: bool = LOCAL_CHROME_HEADLESS):
    return await tencent_cookie_gen(account_file, qrcode_callback=qrcode_callback, headless=headless)


async def weixin_setup(
    account_file,
    handle=False,
    return_detail=False,
    qrcode_callback=None,
    headless: bool = LOCAL_CHROME_HEADLESS,
):
    return await tencent_setup(
        account_file,
        handle=handle,
        return_detail=return_detail,
        qrcode_callback=qrcode_callback,
        headless=headless,
    )


class TencentBaseUploader(BaseVideoUploader):
    def __init__(
        self,
        publish_date: datetime | int,
        account_file,
        publish_strategy: str = TENCENT_PUBLISH_STRATEGY_IMMEDIATE,
        debug: bool = DEBUG_MODE,
        headless: bool = LOCAL_CHROME_HEADLESS,
        collection_name: str | None = None,
        mentions: list[str] | None = None,
        location_name: str | None = None,
        poi_id: str | None = None,
        bgm_name: str | None = None,
        product_link: str | None = None,
        product_title: str | None = None,
        shop_product_id: str | None = None,
        content_label: str | None = None,
    ):
        self.publish_date = publish_date
        self.account_file = _resolve_account_file(account_file)
        self.publish_strategy = publish_strategy
        self.debug = debug
        self.headless = headless
        self.collection_name = collection_name
        # 视频号专属能力（逆向 Shipinhao.* 对齐）：@提及 / POI 定位 /
        # 背景音乐 / 小店商品挂车。全部可选，缺失时跳过不阻断主流程。
        self.mentions = [str(item).strip().lstrip("@") for item in (mentions or []) if str(item).strip()]
        self.location_name = str(location_name or "").strip()
        self.poi_id = str(poi_id or "").strip()
        self.bgm_name = str(bgm_name or "").strip()
        self.product_link = str(product_link or "").strip()
        self.product_title = str(product_title or "").strip()
        self.shop_product_id = str(shop_product_id or "").strip()
        self.content_label = content_label
        self.local_executable_path = LOCAL_CHROME_PATH

    async def validate_base_args(self):
        if not os.path.exists(self.account_file):
            raise ResourceMissingError(f"cookie文件不存在，请先完成视频号登录: {self.account_file}")
        if not await cookie_auth(self.account_file):
            raise AuthExpiredError(f"cookie文件已失效，请先完成视频号登录: {self.account_file}")
        if self.publish_strategy not in {TENCENT_PUBLISH_STRATEGY_IMMEDIATE, TENCENT_PUBLISH_STRATEGY_SCHEDULED}:
            raise ValueError(f"不支持的发布策略: {self.publish_strategy}")

        if self.publish_strategy == TENCENT_PUBLISH_STRATEGY_SCHEDULED:
            self.publish_date = self.validate_publish_date(self.publish_date)
        else:
            self.publish_date = 0

    async def wait_for_realtime_verification(
        self,
        page: Page,
        qr_path: str | Path | None = None,
        timeout_seconds: float = 10 * 60,
        poll_interval_seconds: float = 2,
    ) -> Path | None:
        dialog = page.locator("div.weui-desktop-dialog__wrp:visible").filter(has_text="实名验证").first
        if not await dialog.count() or not await dialog.is_visible():
            return None

        output_path = Path(qr_path) if qr_path else Path(self.account_file).with_name(
            f"{Path(self.account_file).stem}_verification_qr.png"
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        await dialog.screenshot(path=str(output_path))
        tencent_logger.warning(_msg("📱", f"需要管理员微信扫码完成实名验证: {output_path}"))

        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while await dialog.count() and await dialog.is_visible():
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("等待视频号管理员实名验证超时")
            await asyncio.sleep(poll_interval_seconds)

        tencent_logger.success(_msg("🥳", "管理员实名验证已完成，继续发表"))
        return output_path

    async def set_schedule_time_tencent(self, page: Page, publish_date: datetime):
        label_element = page.locator("label").filter(has_text="定时").nth(1)
        await label_element.click()
        await page.click('input[placeholder="请选择发表时间"]')

        current_month = publish_date.strftime("%m月")
        page_month = await page.inner_text('span.weui-desktop-picker__panel__label:has-text("月")')
        if page_month != current_month:
            await page.click("button.weui-desktop-btn__icon__right")

        elements = await page.query_selector_all("table.weui-desktop-picker__table a")
        for element in elements:
            if "weui-desktop-picker__disabled" in await element.evaluate("el => el.className"):
                continue
            text = await element.inner_text()
            if text.strip() == str(publish_date.day):
                await element.click()
                break

        await page.click('input[placeholder="请选择时间"]')
        await page.keyboard.press("Control+KeyA")
        await page.keyboard.type(publish_date.strftime("%H"))
        await page.keyboard.press("Enter")  # 确认小时并关闭时间下拉
        await page.wait_for_timeout(500)
        # 收起时间选择浮层：直接点描述区可能被 weui-desktop-dialog 遮挡，做容错
        try:
            await page.locator("div.input-editor").click(timeout=5000)
        except Exception:
            await page.keyboard.press("Escape")

    async def open_upload_page(self, page: Page) -> None:
        # 视频号已改版：直接全页加载 /platform/post/create 会被跳回 /platform 首页，
        # 发布表单 iframe 只加载空壳（Vue 不挂载），页面上没有任何 input[type=file]。
        # 正确入口：先进首页，再点可见的「发表视频」按钮做客户端跳转，表单才会真正挂载。
        await page.goto(TENCENT_HOME_URL, timeout=120000, wait_until="domcontentloaded")
        # cookie 失效时前端 JS 会跳转到登录页, 提前发现并报明确的错误
        try:
            await page.wait_for_url("**/login.html**", timeout=8000)
            raise AuthExpiredError("视频号 cookie 已失效（被跳转到登录页），请重新扫码登录后再发布")
        except TimeoutError:
            pass  # 8 秒内未跳转, 正常
        except AuthExpiredError:
            # 类型化异常必须原样抛出——下面那个 ``except Exception: pass``
            # 会把它静默吞掉，登录失效就被当成了"没跳转"，然后继续发布，
            # 结果是拿一个失效的会话在平台上反复操作。
            raise
        except Exception:
            pass
        if any("open.weixin.qq.com/connect/qrconnect" in fr.url for fr in page.frames):
            raise AuthExpiredError("视频号 cookie 已失效（被跳转到登录页），请重新扫码登录后再发布")
        # 视频号页面长期保持轮询/长连接，networkidle 往往等满超时才返回。
        # 上传表单是否就绪由 upload_video_file 轮询 input[type=file] 判断。
        # 注意：get_by_text("发表视频") 会命中一个隐藏的说明 <p>（不可点）；
        # 首页真正可点的入口是 button.weui-desktop-btn。
        publish_entry = page.locator("button.weui-desktop-btn", has_text="发表视频").first
        try:
            await publish_entry.wait_for(state="visible", timeout=30000)
            await publish_entry.click()
        except Exception:
            # 兜底：按钮没点到时退回老逻辑直接跳转（可能仍是空壳，但保持向后兼容）
            await page.goto(TENCENT_UPLOAD_URL, timeout=120000, wait_until="domcontentloaded")
        try:
            await page.wait_for_url("**/platform/post/create", timeout=120000)
        except Exception:
            pass

        # 上传表单在 micro/content/post/create 这个 iframe 里，domcontentloaded 时它还是空的。
        # 不再等 networkidle（页面常有长连接，会白等 30 秒），交给 upload_video_file
        # 轮询各 frame 的 input[type=file]，表单真正挂载后立即继续。

    async def upload_video_file(self, page: Page, file_path: str) -> None:
        # 对齐蚁小二 shipinghaoRun：wujie 微前端把编辑器藏在 shadowRoot 里，
        # frame 遍历扫不到；先 JS 穿透 shadow 取到 input 句柄直接注入，
        # 失败再走 CDP DOM.setFileInputFiles 兜底，最后才回落常规 locator。
        async def find_file_input():
            for fr in page.frames:  # 主 frame + 所有 iframe（视频号编辑器可能在 iframe 内）
                try:
                    fi = fr.locator('input[type="file"]')
                    if await fi.count():
                        return fi.first
                except Exception:
                    continue
            # wujie 微前端：编辑器藏在 shadowRoot 里，frame 遍历扫不到。
            # 用 JS 穿透 shadowRoot 直接拿 input 句柄（对齐蚁小二 shipinghaoRun）。
            try:
                handle = await page.evaluate_handle(
                    """() => {
                        const walk = (root) => {
                            if (!root || !root.querySelectorAll) return null;
                            const inputs = root.querySelectorAll('input[type="file"]');
                            for (const el of inputs) { if (el) return el; }
                            const all = root.querySelectorAll('*');
                            for (const el of all) {
                                if (el.shadowRoot) {
                                    const hit = walk(el.shadowRoot);
                                    if (hit) return hit;
                                }
                            }
                            return null;
                        };
                        return walk(document);
                    }"""
                )
                try:
                    element = handle.as_element()
                except Exception:
                    element = None
                if element is not None:
                    return element
                try:
                    await handle.dispose()
                except Exception:
                    pass
            except Exception:
                pass
            return None

        async def cdp_inject_files() -> bool:
            """CDP 兜底：DOM.getDocument + DOM.querySelector 穿透 shadow 注入文件。"""
            try:
                session = page.context.new_cdp_session(page)
                if inspect.isawaitable(session):
                    session = await session
                doc = session.send("DOM.getDocument", {"depth": -1, "pierce": True})
                if inspect.isawaitable(doc):
                    doc = await doc
                root = (doc or {}).get("root", {})
                query = session.send(
                    "DOM.querySelector",
                    {"nodeId": root.get("nodeId"), "selector": 'input[type="file"]'},
                )
                if inspect.isawaitable(query):
                    query = await query
                node_id = (query or {}).get("nodeId")
                if not node_id:
                    return False
                res = session.send(
                    "DOM.setFileInputFiles", {"files": [str(file_path)], "nodeId": node_id}
                )
                if inspect.isawaitable(res):
                    await res
                return True
            except Exception as exc:
                tencent_logger.debug(_msg("🧾", f"CDP 文件注入兜底失败（继续走常规通道）: {exc}"))
                return False

        fi = await find_file_input()
        clicked_publish = False
        for _ in range(60):
            if fi is not None:
                break
            if not clicked_publish:
                # 新版视频号助手可能先落在首页，且「发表视频」按钮异步出现。
                # 持续轮询所有可访问 button；Patchright 在当前页面上按名称精确匹配不稳定。
                try:
                    publish_buttons = await page.get_by_role("button").all()
                except Exception:
                    publish_buttons = []
                for candidate in publish_buttons:
                    try:
                        button_text = (await candidate.inner_text()).strip()
                        is_visible = await candidate.is_visible()
                    except Exception:
                        continue
                    if "发表视频" in button_text and is_visible:
                        await candidate.click(force=True)
                        clicked_publish = True
                        break
            fi = await find_file_input()
            if fi is None:
                await asyncio.sleep(1)
        if fi is None:
            # 蚁小二兜底顺序：JS 句柄 → 主进程 CDP DOM.setFileInputFiles → 常规报错。
            # shadow 内的 input 用 locator 点不中时，直接走 CDP 按 nodeId 注入文件。
            if await cdp_inject_files():
                tencent_logger.success(_msg("🥳", "已通过 CDP 兜底注入视频文件（shadow 穿透）"))
                return
            # 留现场：这个错误的可能原因太多（没登录 / 落到首页 / iframe 没加载完 /
            # 平台改版），只看错误字符串没法区分，截图能一眼看出是哪种。
            try:
                shot = Path(BASE_DIR) / "debug_tencent_no_file_input.png"
                await page.screenshot(path=str(shot), full_page=True)
                tencent_logger.info(_msg(
                    "📸",
                    f"失败现场已截图 {shot}; url={page.url}; "
                    f"frames={[fr.url[:80] for fr in page.frames]}",
                ))
            except Exception:
                pass
            raise RuntimeError("未找到视频号文件上传框")
        try:
            await fi.set_input_files(file_path)
        except Exception:
            # ElementHandle / locator 差异：直接注入失败时再走一次 CDP 兜底。
            if await cdp_inject_files():
                tencent_logger.success(_msg("🥳", "已通过 CDP 兜底注入视频文件（set_input_files 失败后）"))
                return
            raise

    async def set_short_title(self, page: Page, title: str, short_title: str | None = None) -> None:
        # 视频号「短标题」即界面上要求填写的“标题”（那个大编辑区其实是“视频描述”）。
        # 走 format_str_for_short_title 保证长度落在 7~15，避免发布时被校验拦下。
        value = format_str_for_short_title(short_title or title)
        # 优先用 placeholder 定位（已 dump 验证更稳），兜底旧的“短标题”相邻 input。
        field = page.locator('input[placeholder="填写短标题有机会获得更多流量"]').first
        if not await field.count():
            field = (
                page.get_by_text("短标题", exact=True)
                .locator("..")
                .locator("xpath=following-sibling::div")
                .locator('span input[type="text"]')
            )
        if await field.count():
            await field.fill(value)
            tencent_logger.info(_msg("🏷️", f"短标题已填写（{len(value)}字）：{value}"))
        else:
            tencent_logger.info(_msg("🧾", "未找到短标题输入框，跳过短标题"))

    async def _dismiss_switch_account_dialog(self, page: Page) -> None:
        # 视频号上传后偶发弹出「切换视频号」对话框(.changeAccount-dialog / .common-dialog)遮挡发布表单。
        # 它带「取消」按钮、非强制，点「取消」/ 右上角 × / Esc 跳过即可，用当前账号继续发布。
        cancel = page.locator('.changeAccount-dialog button:has-text("取消")').first
        closeb = page.locator('.changeAccount-dialog .weui-desktop-dialog__close-btn').first
        for cand in (cancel, closeb):
            try:
                if await cand.count() and await cand.is_visible():
                    await cand.click(timeout=2000)
                    await page.wait_for_timeout(600)
                    return
            except Exception:
                continue
        try:
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(600)
        except Exception:
            pass

    async def fill_title_and_tags(self, page: Page) -> None:
        # 上传后偶发「切换视频号」弹窗遮挡描述框，点不动就关弹窗重试（以能点中描述框为成功标志）。
        for _ in range(4):
            try:
                await page.locator("div.input-editor").click(timeout=5000)
                break
            except Exception:
                await self._dismiss_switch_account_dialog(page)
                await page.wait_for_timeout(500)
        else:
            await page.locator("div.input-editor").click(timeout=8000)
        await page.keyboard.type(self.title)
        await page.keyboard.press("Enter")
        for tag in self.tags:
            await page.keyboard.type("#" + tag)
            await page.keyboard.press("Space")
        tencent_logger.info(_msg("🏷️", f"成功添加 hashtag: {len(self.tags)}"))

    async def fill_description(self, page: Page) -> None:
        await page.keyboard.press("Enter")
        await page.keyboard.type(self.desc)
        tencent_logger.info(_msg("🏷️", f"成功添加 desc: {len(self.desc)}"))

    async def apply_collection(self, page: Page) -> None:
        """在发布表单页"添加到合集"下拉框按合集名精确选中（页面结构：option-item > .item > .name/.desc）。

        找不到匹配名字的合集时不展开/不选（保持未选状态直接发布，界面允许留空，
        不阻断主发布流程）。旧实现是"下拉项数>1就选第一项"，等价于随机选，已改为精确匹配。
        """
        if not self.collection_name:
            return
        try:
            trigger = page.get_by_text("添加到合集").first
            if await trigger.count() == 0:
                tencent_logger.info(_msg("🧾", "当前页面未发现「添加到合集」入口，跳过归集"))
                return
            dropdown = trigger.locator("xpath=following-sibling::div").first
            await dropdown.click(timeout=8000)
            await page.wait_for_timeout(800)

            option = dropdown.locator(".option-list-wrap .option-item").filter(
                has=page.locator(f'.name:text-is("{self.collection_name}")')
            )
            if await option.count() == 0:
                tencent_logger.warning(
                    _msg("😵", f"合集下拉框未找到「{self.collection_name}」，跳过归集，保持未选状态")
                )
                await page.keyboard.press("Escape")
                await page.wait_for_timeout(300)
                return

            # headless 下 option 常报 "element is not visible"：下拉列表开在视口外/
            # 在 .option-list-wrap 滚动容器内，headful（大窗口）时在视野里能直接点中，
            # headless 默认视口小就点不中。先把目标 option 滚进视野再点；普通 click
            # 仍被判不可见时 → force 点击（跳过可见性 actionability）→ 派发原生 click 兜底。
            target = option.first
            try:
                await target.scroll_into_view_if_needed(timeout=3000)
            except Exception:
                pass
            try:
                await target.click(timeout=4000)
            except Exception:
                try:
                    await target.click(force=True, timeout=4000)
                except Exception:
                    await target.dispatch_event("click")
            await page.wait_for_timeout(500)
            tencent_logger.success(_msg("🥳", f"已选择合集：{self.collection_name}"))
        except Exception as exc:
            tencent_logger.warning(_msg("😵", f"选择合集失败，跳过归集继续发布: {exc}"))
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass

    async def apply_mentions(self, page: Page) -> None:
        """@提及：描述区内输入 @昵称 后从候选列表精确选择。

        逆向 Shipinhao 的 finder XML 是分段 value + at 索引，直接拼纯文本
        不会生成可点击的提及。这里走页面候选选择，找不到精确匹配就跳过，
        绝不猜测点第一个（点错人是线上事故）。
        """
        if not self.mentions:
            return
        try:
            editor = page.locator("div.input-editor").first
            if not await editor.count():
                return
            for nickname in self.mentions:
                name = str(nickname or "").strip().lstrip("@")
                if not name:
                    continue
                try:
                    await editor.click(timeout=5000)
                    await page.keyboard.type("@" + name)
                    await page.wait_for_timeout(1200)
                    candidate = page.locator(
                        f'[class*="mention"] :text-is("{name}"), '
                        f'[class*="at-"] :text-is("{name}"), '
                        f'[role="option"]:has-text("{name}")'
                    ).first
                    if await candidate.count():
                        try:
                            if await candidate.is_visible():
                                await candidate.click(timeout=3000)
                                await page.wait_for_timeout(400)
                                tencent_logger.success(_msg("🥳", f"已@提及：{name}"))
                                continue
                        except Exception:
                            pass
                    await page.keyboard.press("Escape")
                    tencent_logger.warning(_msg("😵", f"未找到@{name}的精确候选，跳过该提及"))
                except Exception as exc:
                    tencent_logger.warning(_msg("😵", f"@提及{name}失败，跳过继续发布：{exc}"))
        except Exception as exc:
            tencent_logger.warning(_msg("😵", f"@提及流程异常，跳过：{exc}"))

    async def apply_location(self, page: Page) -> None:
        """POI 定位：按地点名搜索并精确选择（对应 helper_search_location）。"""
        if not self.location_name and not self.poi_id:
            return
        try:
            entry = page.get_by_text("添加地点", exact=False).first
            if not await entry.count():
                entry = page.get_by_text("位置", exact=False).first
            if not await entry.count():
                tencent_logger.info(_msg("🧾", "当前页面未发现位置入口，跳过定位"))
                return
            await entry.click(timeout=5000)
            await page.wait_for_timeout(800)
            search = page.locator('input[placeholder*="搜索地点"], input[placeholder*="搜索位置"]').first
            if not await search.count():
                tencent_logger.info(_msg("🧾", "未找到地点搜索框，跳过定位"))
                try:
                    await page.keyboard.press("Escape")
                except Exception:
                    pass
                return
            keyword = self.location_name or self.poi_id
            await search.fill(keyword)
            await page.wait_for_timeout(1200)
            option = page.locator(f'[role="option"]:has-text("{keyword}")').first
            if await option.count():
                try:
                    await option.click(timeout=4000)
                    tencent_logger.success(_msg("🥳", f"已添加地点：{keyword}"))
                    return
                except Exception:
                    pass
            tencent_logger.warning(_msg("😵", f"未找到地点「{keyword}」的精确匹配，跳过定位"))
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
        except Exception as exc:
            tencent_logger.warning(_msg("😵", f"设置地点失败，跳过继续发布：{exc}"))
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass

    async def apply_bgm(self, page: Page) -> None:
        """背景音乐：按音乐名搜索并选择（对应 get_bgm_list）。"""
        if not self.bgm_name:
            return
        try:
            entry = page.get_by_text("添加音乐", exact=False).first
            if not await entry.count():
                entry = page.get_by_text("背景音乐", exact=False).first
            if not await entry.count():
                tencent_logger.info(_msg("🧾", "当前页面未发现音乐入口，跳过配乐"))
                return
            await entry.click(timeout=5000)
            await page.wait_for_timeout(800)
            search = page.locator('input[placeholder*="搜索音乐"], input[placeholder*="搜索"]').first
            if await search.count():
                await search.fill(self.bgm_name)
                await page.wait_for_timeout(1200)
                option = page.locator(f'[role="option"]:has-text("{self.bgm_name}")').first
                if await option.count():
                    try:
                        await option.click(timeout=4000)
                        tencent_logger.success(_msg("🥳", f"已选择背景音乐：{self.bgm_name}"))
                        return
                    except Exception:
                        pass
            tencent_logger.warning(_msg("😵", f"未找到音乐「{self.bgm_name}」，跳过配乐"))
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
        except Exception as exc:
            tencent_logger.warning(_msg("😵", f"设置背景音乐失败，跳过继续发布：{exc}"))
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass

    async def apply_shop_product(self, page: Page) -> None:
        """小店商品挂车：按商品名/链接选择（对应 shop/search_products）。

        有 shop_product_id 或 product_link 时才尝试；找不到精确匹配就跳过，
        不阻断主发布流程。
        """
        keyword = self.shop_product_id or self.product_title or self.product_link
        if not keyword:
            return
        try:
            entry = page.get_by_text("添加商品", exact=False).first
            if not await entry.count():
                entry = page.get_by_text("挂车", exact=False).first
            if not await entry.count():
                entry = page.get_by_text("小店", exact=False).first
            if not await entry.count():
                tencent_logger.info(_msg("🧾", "当前页面未发现商品入口，跳过挂车"))
                return
            await entry.click(timeout=5000)
            await page.wait_for_timeout(1000)
            search = page.locator('input[placeholder*="搜索商品"], input[placeholder*="搜索"]').first
            if await search.count():
                await search.fill(keyword[:64])
                await page.wait_for_timeout(1200)
                option = page.locator(f'[role="option"]:has-text("{keyword[:16]}")').first
                if await option.count():
                    try:
                        await option.click(timeout=4000)
                        tencent_logger.success(_msg("🥳", f"已挂车商品：{keyword[:32]}"))
                        return
                    except Exception:
                        pass
            tencent_logger.warning(_msg("😵", f"未找到商品「{keyword[:32]}」，跳过挂车"))
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
        except Exception as exc:
            tencent_logger.warning(_msg("😵", f"挂车商品失败，跳过继续发布：{exc}"))
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass

    async def apply_original_statement(self, page: Page) -> None:
        # 视频号「视频标注」下拉：本项目成片经 AI 处理（TTS 配音、AI 字幕、AI 前贴片），
        # 依平台合规要求如实选「含AI生成内容」（与「内容为转载」等并列，选定即可、无需填写来源）。
        # 注意：这与上方独立的「声明原创」复选框是两个不同字段，本项目走 AI 标注、不勾原创声明。
        label_text = getattr(self, "content_label", None) or "含AI生成内容"
        try:
            entry = page.get_by_text("选择视频标注", exact=True).first
            if not await entry.count():
                tencent_logger.info(_msg("🧾", "当前页面未发现「视频标注」入口，跳过标注继续发布"))
                return
            await entry.click()
            await page.wait_for_timeout(800)
            option = page.get_by_text(label_text, exact=True).first
            await option.wait_for(state="visible", timeout=5000)
            await option.click()
            await page.wait_for_timeout(500)
            tencent_logger.success(_msg("🏷️", f"视频标注已选择：{label_text}"))
        except Exception as exc:
            tencent_logger.warning(_msg("😵", f"设置视频标注「{label_text}」失败，跳过继续发布：{exc}"))

    async def wait_for_upload_complete(
        self, page: Page, timeout_seconds: int = 3600, max_retries: int = 3
    ) -> None:
        """等上传完成。

        **必须有个头，而且重试必须有上限。** 原来是没有出口的 while True：上传出错就
        删掉重传，失败再删再传，永远循环；中间每 2 秒打一行「正在上传视频中...」——
        这条日志和真的在传一模一样，从外面完全分不出。

        实测（2026-08-11，172MB / 上行 ~0.5Mbps）：每次传到 4 分钟左右报错，然后重来，
        整整循环了近 2 小时也不会停，进程也不会退。用户看到的只有「正在上传视频中」，
        真相是同一段视频被反复上传了 20 多次。

        默认 1 小时 / 3 次重试：慢网络上大文件确实会传很久，上限要给够；
        但到点、或者重试用完，就带现场截图明确报错，不要静默地转下去。
        """
        deadline = time.monotonic() + timeout_seconds
        last_report = 0.0
        retries = 0
        while True:
            if time.monotonic() > deadline:
                try:
                    shot = Path(BASE_DIR) / "debug_tencent_upload_timeout.png"
                    await page.screenshot(path=str(shot), full_page=True)
                    tencent_logger.error(_msg("📸", f"上传超时现场已截图 {shot}"))
                except Exception:
                    pass
                raise RuntimeError(
                    f"视频号上传超过 {timeout_seconds} 秒仍未完成（「发表」按钮一直不可用）"
                )
            try:
                publish_button = page.locator('div.form-btns button:has-text("发表"):visible').first
                if await publish_button.count():
                    button_class = await publish_button.get_attribute("class")
                    if (
                        not await publish_button.is_disabled()
                        and (not button_class or "weui-desktop-btn_disabled" not in button_class)
                    ):
                        tencent_logger.info(_msg("🥳", "视频上传完毕"))
                        break

                # 每 2 秒刷一行同样的话没有信息量，只是把日志冲爆（实测 50 分钟刷了 1600 行）。
                # 30 秒一行，并且带上已等多久——「还要多久」是这里唯一有用的信息。
                now = time.monotonic()
                if now - last_report >= 30:
                    waited = int(timeout_seconds - (deadline - now))
                    tencent_logger.info(_msg("🏃", f"正在上传视频中...（已等 {waited} 秒）"))
                    last_report = now
                await asyncio.sleep(2)

                upload_failed = await page.locator("div.status-msg.error").count()
                delete_button = await page.locator('div.media-status-content div.tag-inner:has-text("删除")').count()
                if upload_failed and delete_button:
                    retries += 1
                    if retries > max_retries:
                        try:
                            shot = Path(BASE_DIR) / "debug_tencent_upload_failed.png"
                            await page.screenshot(path=str(shot), full_page=True)
                            tencent_logger.error(_msg("📸", f"上传反复失败，现场已截图 {shot}"))
                        except Exception:
                            pass
                        raise RuntimeError(
                            f"视频号上传连续失败 {max_retries} 次，已停止重试"
                            "（常见原因：文件过大、上行带宽太慢导致平台侧超时，或走了代理/VPN）"
                        )
                    tencent_logger.error(_msg("😵", f"发现上传出错了，准备重试（第 {retries}/{max_retries} 次）"))
                    await self.handle_upload_error(page)
            except RuntimeError:
                raise
            except Exception:
                await asyncio.sleep(2)

    async def _visible_publish_errors(self, page: Page) -> list[str]:
        selectors = (
            ".weui-desktop-form__msg, .weui-desktop-form__validator, "
            "[class*='error-msg'], [class*='error-text'], [class*='form__msg']"
        )
        found = []
        for item in await page.locator(selectors).all():
            try:
                if await item.is_visible():
                    text = (await item.inner_text()).strip()
                    if text and text not in found:
                        found.append(text)
            except Exception:
                continue
        return found

    async def _raise_publish_failure(self, page: Page, headline: str) -> None:
        errors = await self._visible_publish_errors(page)
        try:
            shot = Path(BASE_DIR) / "debug_tencent_publish_failed.png"
            await page.screenshot(path=str(shot), full_page=True)
            tencent_logger.error(_msg("📸", f"发表失败现场已截图 {shot}"))
        except Exception:
            pass
        detail = "；".join(errors[:3])
        raise RuntimeError(headline + (f"：{detail}" if detail else ""))

    async def _verify_published_post(self, page: Page, title: str,
                                     captured_responses: list) -> dict:
        """Verify an immediate post through the authenticated post-list API."""
        payloads = []

        async def collect():
            for response in captured_responses:
                try:
                    payloads.append(await response.json())
                except Exception:
                    continue

        try:
            await page.goto(TENCENT_MANAGE_URL, timeout=120000, wait_until="domcontentloaded")
        except Exception as exc:
            tencent_logger.warning(_msg("⚠️", f"打开视频号作品列表失败，将继续直接回查：{exc}"))
        await asyncio.sleep(6)
        await collect()
        matched = match_tencent_post(payloads, title)
        if matched:
            return {
                "verified": True,
                "state": matched["state"],
                "post_id": matched["post_id"],
                "remote_status": matched["raw_status"],
                "publish_time": matched["publish_time"],
                "verification": "post-list-network",
            }

        # The official list page usually emits the API response itself. If the
        # micro-frontend changed its polling shape, repeat the same authenticated
        # call from the page context while retaining its cookies and headers.
        #
        # 注意 query 参数：列表接口的模糊搜索**并不可靠**（实测带连字符的标题
        # 会被过滤成空列表），所以前两次带标题查，后两次不带 query 拉第一页本地匹配。
        for query in (str(title), str(title), "", ""):
            try:
                payload = await page.evaluate(
                    """async ({url, title}) => {
                        const response = await fetch(url, {
                          method: 'POST', credentials: 'include',
                          headers: {'Content-Type': 'application/json;charset=UTF-8'},
                          body: JSON.stringify({offset: 0, pageSize: 30, query: title})
                        });
                        const text = await response.text();
                        if (!response.ok) return {error: `HTTP ${response.status}`, text};
                        try { return JSON.parse(text); } catch (_) { return {text}; }
                    }""",
                    {"url": TENCENT_POST_LIST_API, "title": str(query)},
                )
            except Exception:
                payload = None
            if payload:
                payloads.append(payload)
                matched = match_tencent_post(payloads, title)
                if matched:
                    return {
                        "verified": True,
                        "state": matched["state"],
                        "post_id": matched["post_id"],
                        "remote_status": matched["raw_status"],
                        "publish_time": matched["publish_time"],
                        "verification": "post-list-api",
                    }
            await asyncio.sleep(3)

        # 已经确认离开编辑页（表单已提交），只是列表暂时读不到 —— **绝不抛异常**：
        # 上层会把异常当 transient 重试，结果同一素材被发两遍（线上已发生过：
        # 12:02 和 12:03 各发了一条）。这里返回"已提交、待核验"，由跟踪器低频回查。
        tencent_logger.warning(
            _msg("⏳", "视频号表单已提交，但列表暂未回读到；标记为已提交待核验，不重复发布")
        )
        return {
            "verified": False,
            "state": "submitted",
            "remote_status": "submitted",
            "post_id": "",
            "verification": "post-list-pending",
        }

    async def submit_publish(self, page: Page) -> dict:
        is_draft = getattr(self, "is_draft", False)
        is_scheduled = (
            not is_draft
            and self.publish_strategy == TENCENT_PUBLISH_STRATEGY_SCHEDULED
            and self.publish_date != 0
        )
        captured_responses = []

        def capture_post_list(response):
            try:
                if "/post/post_list" in response.url:
                    captured_responses.append(response)
            except Exception:
                pass

        page.on("response", capture_post_list)
        publish_btn = None
        for _ in range(30):
            await self._dismiss_switch_account_dialog(page)
            try:
                await page.evaluate("""() => document.querySelectorAll('.mask, .changeAccount-dialog, .common-dialog').forEach(e => e.remove())""")
            except Exception:
                pass
            # 三平台收拢：优先走 selector_adapters 发布候选（远端 yaml 可覆盖），
            # get_by_role 仅作兜底，平台改版不再改代码发版。
            candidate = None
            try:
                import selector_adapters as _ad
                for _cand in _ad.publish_candidates("tencent", "publish_button"):
                    try:
                        _sel = str((_cand or {}).get("selector") or "")
                        if not _sel:
                            continue
                        # 草稿模式只点“保存草稿”，正式模式只点“发表”，避免误触。
                        if is_draft and "保存草稿" not in _sel:
                            continue
                        if not is_draft and "保存草稿" in _sel:
                            continue
                        _loc = page.locator(_sel).first
                        if await _loc.count() and await _loc.is_visible():
                            candidate = _loc
                            break
                    except Exception:
                        continue
            except Exception:
                candidate = None
            if candidate is None:
                candidate = page.get_by_role("button", name="发表", exact=True).first if not is_draft else page.get_by_role("button", name="保存草稿").first
            try:
                if await candidate.count() and await candidate.is_visible():
                    publish_btn = candidate
                    break
            except Exception:
                pass
            await asyncio.sleep(1)
        if publish_btn is None:
            await self._raise_publish_failure(page, "未找到可用的发表按钮")

        # 先检查平台表单校验，避免对置灰按钮反复点击直到超时。
        await asyncio.sleep(1)
        button_class = await publish_btn.get_attribute("class") or ""
        if await publish_btn.is_disabled() or "weui-desktop-btn_disabled" in button_class:
            await self._raise_publish_failure(page, "视频号表单校验未通过")

        try:
            await publish_btn.click(timeout=4000)
        except Exception:
            await publish_btn.evaluate("el => el.click()")
        tencent_logger.info(_msg("🏃", "已点击发表，等待视频号确认..."))

        confirmed = False
        deadline = time.monotonic() + (30 if is_draft else 60)
        while time.monotonic() < deadline:
            await asyncio.sleep(1)
            current_url = page.url
            if is_draft and ("post/list" in current_url or "draft" in current_url):
                tencent_logger.success(_msg("🥳", "视频草稿保存成功"))
                return {"verified": True, "state": "draft", "post_id": "",
                        "remote_status": "draft", "verification": "page-url"}
            if not is_draft and "/post/create" not in current_url:
                confirmed = True
                break
            try:
                if not await publish_btn.is_visible():
                    confirmed = True
                    break
            except Exception:
                confirmed = True
                break
            for marker in ("发表成功", "发布成功", "已发表"):
                locator = page.get_by_text(marker)
                for index in range(min(await locator.count(), 5)):
                    try:
                        if await locator.nth(index).is_visible():
                            confirmed = True
                            break
                    except Exception:
                        continue
                if confirmed:
                    break
            if await self._visible_publish_errors(page):
                await self._raise_publish_failure(page, "视频号发表失败")
            if confirmed:
                break

        if not confirmed:
            await self._raise_publish_failure(page, "视频号发表超时，请检查表单提示")
        if is_scheduled:
            tencent_logger.success(_msg("🥳", f"视频号图文/视频已预约发布：{self.publish_date}"))
            return {
                "verified": True, "state": "scheduled", "post_id": "",
                "remote_status": "scheduled", "publish_time": str(self.publish_date),
                "verification": "page-confirmation",
            }
        result = await self._verify_published_post(page, self.title, captured_responses)
        if result["state"] in {"failed", "removed"}:
            raise RuntimeError(
                f"视频号作品状态为 {result['state']}（{result.get('remote_status') or '平台未返回原因'}）"
            )
        tencent_logger.success(_msg("🥳", f"作品已回查：{result['state']}，ID {result['post_id']}"))
        return result


class TencentVideo(TencentBaseUploader):
    def __init__(
        self,
        title,
        file_path,
        tags,
        publish_date: datetime | int,
        account_file,
        category=None,
        is_draft=False,
        desc: str | None = None,
        thumbnail_path: str | None = None,
        thumbnail_landscape_path: str | None = None,
        thumbnail_portrait_path: str | None = None,
        short_title: str | None = None,
        publish_strategy: str = TENCENT_PUBLISH_STRATEGY_IMMEDIATE,
        debug: bool = DEBUG_MODE,
        headless: bool = LOCAL_CHROME_HEADLESS,
        collection_name: str | None = None,
        mentions: list[str] | None = None,
        location_name: str | None = None,
        poi_id: str | None = None,
        bgm_name: str | None = None,
        product_link: str | None = None,
        product_title: str | None = None,
        shop_product_id: str | None = None,
        content_label: str | None = None,
    ):
        super().__init__(
            publish_date=publish_date,
            account_file=account_file,
            publish_strategy=publish_strategy,
            debug=debug,
            headless=headless,
            collection_name=collection_name,
            mentions=mentions,
            location_name=location_name,
            poi_id=poi_id,
            bgm_name=bgm_name,
            product_link=product_link,
            product_title=product_title,
            shop_product_id=shop_product_id,
            content_label=content_label,
        )
        self.title = title
        self.file_path = file_path
        self.tags = tags or []
        self.category = category
        self.is_draft = is_draft
        self.desc = desc or ""
        self.thumbnail_path = thumbnail_path
        self.thumbnail_landscape_path = thumbnail_landscape_path
        self.thumbnail_portrait_path = thumbnail_portrait_path or thumbnail_path
        self.short_title = short_title

    async def validate_upload_args(self):
        await self.validate_base_args()
        if not self.title or not str(self.title).strip():
            raise ValueError("视频模式下，title 是必须的")
        self.file_path = str(self.validate_video_file(self.file_path))
        if self.thumbnail_landscape_path:
            self.thumbnail_landscape_path = str(self.validate_image_file(self.thumbnail_landscape_path))
        if self.thumbnail_portrait_path:
            self.thumbnail_portrait_path = str(self.validate_image_file(self.thumbnail_portrait_path))

    async def handle_upload_error(self, page: Page) -> None:
        tencent_logger.info(_msg("😵", "视频出错了，重新上传中"))
        await page.locator('div.media-status-content div.tag-inner:has-text("删除")').click()
        await page.get_by_role("button", name="删除", exact=True).click()
        await self.upload_video_file(page, self.file_path)

    async def open_thumbnail_dialog(self, page: Page, selectors: list[str], dialog_titles: list[str]):
        for selector in selectors:
            cover_entry = page.locator(selector).first
            try:
                if not await cover_entry.count():
                    continue
                await cover_entry.wait_for(state="visible", timeout=3000)
                await cover_entry.click()
                await page.wait_for_timeout(500)
                break
            except Exception:
                continue

        for title in dialog_titles:
            cover_dialog = page.locator("div.weui-desktop-dialog").filter(has_text=title).first
            if await cover_dialog.count():
                return cover_dialog
        return None

    async def confirm_thumbnail_crop(self, page: Page) -> None:
        crop_dialog = page.locator("div.weui-desktop-dialog").filter(has_text="裁剪封面图").first
        if not await crop_dialog.count():
            return

        try:
            await crop_dialog.wait_for(state="visible", timeout=10000)
            crop_confirm_button = crop_dialog.locator(
                'div.weui-desktop-dialog__ft button.weui-desktop-btn_primary:has-text("确定")'
            ).first
            if await crop_confirm_button.count():
                await crop_confirm_button.wait_for(state="visible", timeout=5000)
                await crop_confirm_button.click()
                await page.wait_for_timeout(1000)
        except Exception as exc:
            tencent_logger.warning(_msg("😵", f"封面裁剪确认时出错，小人继续尝试保存主弹窗: {exc}"))

    async def upload_thumbnail_in_dialog(self, page: Page, cover_dialog, thumbnail_path: str) -> None:
        await cover_dialog.wait_for(state="visible", timeout=5000)
        file_input = cover_dialog.locator('.single-cover-uploader-wrap input[type="file"]').first
        await file_input.wait_for(state="attached", timeout=10000)
        await file_input.set_input_files(thumbnail_path)
        await page.wait_for_timeout(2000)

        confirm_button = cover_dialog.locator(
            'div.weui-desktop-dialog__ft button.weui-desktop-btn_primary:has-text("确认")'
        ).first
        await confirm_button.wait_for(state="visible", timeout=10000)
        await confirm_button.click()

    async def set_single_thumbnail(
        self,
        page: Page,
        thumbnail_path: str,
        selectors: list[str],
        dialog_titles: list[str],
        label: str,
    ) -> None:
        cover_dialog = await self.open_thumbnail_dialog(page, selectors, dialog_titles)
        if not cover_dialog:
            tencent_logger.info(_msg("🧍", f"当前页面没有出现{label}封面编辑弹窗，小人先跳过"))
            return

        try:
            await self.upload_thumbnail_in_dialog(page, cover_dialog, thumbnail_path)
            tencent_logger.success(_msg("🥳", f"{label}封面已经设置完成"))
        except Exception as exc:
            tencent_logger.warning(_msg("😵", f"{label}封面设置失败，这次先跳过: {exc}"))

    async def set_thumbnail(self, page: Page) -> None:
        if not self.thumbnail_landscape_path and not self.thumbnail_portrait_path:
            return

        tencent_logger.info(_msg("🖼️", "小人准备设置封面"))

        landscape_selectors = [
            'div.horizontal-cover-wrap:has-text("4:3")',
            'div[class*="cover-wrap"]:has-text("4:3"):has-text("动态")',
            'div:has-text("视频号动态"):has-text("4:3")',
            'div:has-text("横版封面"):has-text("4:3")',
        ]
        portrait_selectors = [
            'div.vertical-cover-wrap:has-text("个人主页卡片"):has-text("3:4")',
            'div.vertical-cover-wrap:has-text("3:4")',
            'div.vertical-cover-wrap:has-text("个人主页卡片")',
        ]

        if self.thumbnail_landscape_path:
            await self.set_single_thumbnail(
                page,
                self.thumbnail_landscape_path,
                landscape_selectors,
                ["编辑视频号动态封面", "编辑动态封面", "编辑封面"],
                "4:3 横版",
            )
        if self.thumbnail_portrait_path:
            await self.set_single_thumbnail(
                page,
                self.thumbnail_portrait_path,
                portrait_selectors,
                ["编辑个人主页卡片", "编辑封面"],
                "3:4 竖版",
            )

    async def prepare_video_for_publish(self, page: Page) -> None:
        await self.wait_for_realtime_verification(page)
        await self.fill_title_and_tags(page)
        await self.fill_description(page)
        await self.apply_mentions(page)
        # 合集不在这里选：此时视频还在上传，上传完成后表单会刷新，
        # 上传中选的合集会被重置/不绑定（"日志说选了、后台没加"的根因）。
        # 改到 wait_for_upload_complete 之后再选，见 upload()。

    def hybrid_block_reason(self) -> str:
        """返回视频号直发的禁用原因；空字符串表示允许 API 优先。"""
        if self.is_draft:
            return "草稿模式保留页面发布"
        if self.publish_strategy != TENCENT_PUBLISH_STRATEGY_IMMEDIATE:
            return "定时发布保留页面发布"
        if any((
            self.collection_name,
            self.mentions,
            self.location_name,
            self.poi_id,
            self.bgm_name,
            self.product_link,
            self.product_title,
            self.shop_product_id,
        )):
            return "合集、定位、配乐、提及或商品等高级选项保留页面发布"
        if self.thumbnail_landscape_path or self.thumbnail_portrait_path:
            return "自定义封面保留页面发布"
        label = self.content_label or "含AI生成内容"
        if label != "含AI生成内容":
            return "非默认视频标注保留页面发布"
        return ""

    async def upload(self, playwright: Playwright) -> None:
        tencent_logger.info(_msg("🧍", "小人先检查 cookie、视频文件和发布时间"))
        await self.validate_upload_args()
        tencent_logger.info(_msg("🥳", "上传前检查通过"))

        fingerprint = _fingerprint_for_account(self.account_file)
        context = await _open_account_context(
            playwright, self.account_file, fingerprint, self.headless,
        )

        try:
            page = await context.new_page()

            from publish_transport import (
                HybridPublisher, form_signature, hybrid_enabled, submitted_result,
            )

            hybrid = None
            block_reason = self.hybrid_block_reason()
            if hybrid_enabled(2) and not block_reason:
                label = self.content_label or "含AI生成内容"
                hybrid = HybridPublisher(
                    2, self.account_file, self.title, self.desc, self.tags,
                    signature=form_signature(
                        declaration=label,
                        scheduled=False,
                    ),
                    media_file=self.file_path,
                    short_title=format_str_for_short_title(self.short_title or self.title),
                )
                hybrid.attach(page)
            elif block_reason:
                tencent_logger.info(_msg("🧭", f"视频号直发未启用（{block_reason}）"))

            await self.open_upload_page(page)
            tencent_logger.info(_msg("🏃", f"小人开始搬运视频: {self.title}"))

            await self.upload_video_file(page, self.file_path)
            await self.prepare_video_for_publish(page)
            await self.wait_for_upload_complete(page)

            if hybrid is not None:
                direct = await hybrid.attempt(page)
                direct_status = str(direct.get("status") or "")
                if direct_status in {"accepted", "unknown"}:
                    captured_responses = []

                    def capture_post_list(response):
                        try:
                            if "/post/post_list" in response.url:
                                captured_responses.append(response)
                        except Exception:
                            pass

                    page.on("response", capture_post_list)
                    result = None
                    try:
                        result = await self._verify_published_post(
                            page, self.title, captured_responses,
                        )
                    except Exception as exc:
                        if direct_status == "accepted":
                            tencent_logger.warning(
                                _msg("⚠️", f"平台接口已接受，但作品列表暂未回查到：{exc}")
                            )
                            result = submitted_result(
                                2, f"平台接口已接受，作品列表暂未回查到：{exc}",
                            )
                    if result is not None:
                        if result.get("state") in {"failed", "removed"}:
                            raise RuntimeError(
                                "视频号作品状态为 "
                                f"{result.get('state')}（{result.get('remote_status') or '平台未返回原因'}）"
                            )
                        await save_account_storage_state(context, self.account_file)
                        return result
                    tencent_logger.warning(
                        _msg("⚠️", "平台接口结果不确定，停止重复提交，请到作品管理人工确认")
                    )
                    await save_account_storage_state(context, self.account_file)
                    return submitted_result(
                        2, str(direct.get("error") or direct.get("reason") or ""),
                    )
                reason = str(direct.get("reason") or direct.get("raw_status") or "")
                if reason:
                    tencent_logger.info(_msg("🧍", f"直发未启用（{reason}），改用页面发布"))

            # 上传完成、表单稳定后再选合集（否则上传中选的会被重置）
            await self.apply_collection(page)
            await self.apply_location(page)
            await self.apply_bgm(page)
            await self.apply_shop_product(page)
            await self.apply_original_statement(page)
            await self.set_thumbnail(page)

            if self.publish_strategy == TENCENT_PUBLISH_STRATEGY_SCHEDULED and self.publish_date != 0:
                await self.set_schedule_time_tencent(page, self.publish_date)

            await self.set_short_title(page, self.title, self.short_title)
            self.publish_result = await self.submit_publish(page)

            await save_account_storage_state(context, self.account_file)
            tencent_logger.success(_msg("🥳", "cookie 更新完毕"))
            return self.publish_result
        finally:
            await context.close()

    async def tencent_upload_video(self):
        async with async_playwright() as playwright:
            return await self.upload(playwright)

    async def main(self):
        return await self.tencent_upload_video()


class TencentNote(TencentBaseUploader):
    def __init__(
        self,
        image_paths,
        note,
        tags,
        publish_date: datetime | int,
        account_file,
        title: str | None = None,
        publish_strategy: str = TENCENT_PUBLISH_STRATEGY_IMMEDIATE,
        debug: bool = DEBUG_MODE,
        headless: bool = LOCAL_CHROME_HEADLESS,
        is_draft: bool = False,
        collection_name: str | None = None,
        mentions: list[str] | None = None,
        location_name: str | None = None,
        poi_id: str | None = None,
        bgm_name: str | None = None,
        product_link: str | None = None,
        product_title: str | None = None,
        shop_product_id: str | None = None,
        content_label: str | None = None,
    ):
        super().__init__(
            publish_date=publish_date,
            account_file=account_file,
            publish_strategy=publish_strategy,
            debug=debug,
            headless=headless,
            collection_name=collection_name,
            mentions=mentions,
            location_name=location_name,
            poi_id=poi_id,
            bgm_name=bgm_name,
            product_link=product_link,
            product_title=product_title,
            shop_product_id=shop_product_id,
            content_label=content_label,
        )
        self.image_paths = image_paths
        self.note = note or ""
        self.title = title or (self.note[:30] if self.note else "")
        self.tags = tags or []
        self.is_draft = is_draft

    async def validate_upload_args(self):
        await self.validate_base_args()
        if not self.title or not str(self.title).strip():
            raise ValueError("图文模式下，title 是必须的")
        if not self.image_paths:
            raise ValueError("图文模式下，图片是必须的")

        if isinstance(self.image_paths, (str, Path)):
            self.image_paths = [self.image_paths]

        normalized_image_paths = []
        for image_path in self.image_paths:
            normalized_image_paths.append(str(self.validate_image_file(image_path)))
        self.image_paths = normalized_image_paths

    async def switch_to_note_mode(self, page: Page) -> None:
        if "finderNewLifeCreate" in page.url:
            return
        candidates = ("发表图文", "图文动态", "图文")
        for scope in page.frames:
            for label in candidates:
                locator = scope.get_by_text(label, exact=True)
                for index in range(min(await locator.count(), 6)):
                    item = locator.nth(index)
                    try:
                        if not await item.is_visible():
                            continue
                        await item.click(timeout=5000)
                        await page.wait_for_timeout(2500)
                        if "finderNewLifeCreate" in page.url or any(
                                "finderNewLifeCreate" in frame.url for frame in page.frames):
                            return
                    except Exception:
                        continue
        try:
            await page.goto(
                TENCENT_NOTE_UPLOAD_URL, timeout=120000, wait_until="domcontentloaded",
            )
            await page.wait_for_timeout(2500)
        except Exception as exc:
            raise RuntimeError(f"无法打开视频号图文发布页：{str(exc)[:200]}") from exc
        if "login" in page.url.lower():
            raise RuntimeError("视频号 cookie 已失效，请重新扫码登录后再发布图文")

    async def upload_note_images(self, page: Page) -> None:
        # 图文同样走 wujie shadow 穿透：先 frame，再 shadow 句柄，最后 CDP 兜底。
        async def shadow_image_handle():
            try:
                handle = await page.evaluate_handle(
                    """() => {
                        const walk = (root) => {
                            if (!root || !root.querySelectorAll) return null;
                            const pref = root.querySelector('input[type="file"][accept*="image"]');
                            if (pref) return pref;
                            const any = root.querySelector('input[type="file"]');
                            if (any) return any;
                            const all = root.querySelectorAll('*');
                            for (const el of all) {
                                if (el.shadowRoot) {
                                    const hit = walk(el.shadowRoot);
                                    if (hit) return hit;
                                }
                            }
                            return null;
                        };
                        return walk(document);
                    }"""
                )
                try:
                    element = handle.as_element()
                except Exception:
                    element = None
                if element is not None:
                    return element
                try:
                    await handle.dispose()
                except Exception:
                    pass
            except Exception:
                pass
            return None

        async def cdp_inject_images() -> bool:
            try:
                import inspect as _inspect
                session = page.context.new_cdp_session(page)
                if _inspect.isawaitable(session):
                    session = await session
                doc = session.send("DOM.getDocument", {"depth": -1, "pierce": True})
                if _inspect.isawaitable(doc):
                    doc = await doc
                root = (doc or {}).get("root", {})
                for selector in ('input[type="file"][accept*="image"]', 'input[type="file"]'):
                    query = session.send(
                        "DOM.querySelector",
                        {"nodeId": root.get("nodeId"), "selector": selector},
                    )
                    if _inspect.isawaitable(query):
                        query = await query
                    node_id = (query or {}).get("nodeId")
                    if not node_id:
                        continue
                    res = session.send(
                        "DOM.setFileInputFiles",
                        {"files": [str(p) for p in self.image_paths], "nodeId": node_id},
                    )
                    if _inspect.isawaitable(res):
                        await res
                    return True
                return False
            except Exception as exc:
                tencent_logger.debug(_msg("🧾", f"图文 CDP 注入兜底失败: {exc}"))
                return False

        file_input = None
        for _ in range(45):
            for frame in page.frames:
                try:
                    preferred = frame.locator('input[type="file"][accept*="image"]')
                    candidate = preferred.first if await preferred.count() else frame.locator('input[type="file"]').first
                    if await candidate.count():
                        file_input = candidate
                        break
                except Exception:
                    continue
            if file_input is not None:
                break
            # frame 扫不到时试一次 shadow 句柄（wujie 微前端）。
            try:
                shadow_el = await shadow_image_handle()
            except Exception:
                shadow_el = None
            if shadow_el is not None:
                file_input = shadow_el
                break
            await asyncio.sleep(1)
        if file_input is None:
            if await cdp_inject_images():
                tencent_logger.success(_msg("🥳", "已通过 CDP 兜底注入图文图片（shadow 穿透）"))
                return
            raise RuntimeError("未找到视频号图文图片上传框，请检查页面是否改版")
        try:
            await file_input.set_input_files(self.image_paths)
        except Exception:
            # Some revisions expose one input per image instead of a multi-file
            # picker. Attach the first file there and fail clearly if the page
            # rejects additional images.
            if len(self.image_paths) != 1:
                raise RuntimeError("视频号当前图文上传框不支持多图，请更新页面适配")
            await file_input.set_input_files(self.image_paths[0])
        await page.wait_for_timeout(3000)
        tencent_logger.info(_msg("🖼️", f"图文图片已提交上传：{len(self.image_paths)} 张"))

    async def fill_note_title_and_tags(self, page: Page) -> None:
        selectors = (
            'input[placeholder*="标题"]', 'textarea[placeholder*="标题"]',
            'input[maxlength="30"]', 'input[maxlength="16"]',
        )
        field = None
        for frame in page.frames:
            for selector in selectors:
                candidate = frame.locator(selector).first
                try:
                    if await candidate.count() and await candidate.is_visible():
                        field = candidate
                        break
                except Exception:
                    continue
            if field is not None:
                break
        if field is None:
            raise RuntimeError("未找到视频号图文标题输入框")
        await field.fill(str(self.title)[:30])
        tencent_logger.info(_msg("🏷️", f"图文标题已填写：{str(self.title)[:30]}"))

    async def fill_note_body(self, page: Page) -> None:
        editor = None
        preferred = (
            '[contenteditable="true"][data-placeholder*="描述"]',
            '[contenteditable="true"][aria-label*="描述"]',
            'textarea[placeholder*="描述"]', 'textarea[placeholder*="正文"]',
            'div[contenteditable="true"]', 'textarea',
        )
        for frame in page.frames:
            for selector in preferred:
                candidate = frame.locator(selector).first
                try:
                    if await candidate.count() and await candidate.is_visible():
                        editor = candidate
                        break
                except Exception:
                    continue
            if editor is not None:
                break
        if editor is None:
            raise RuntimeError("未找到视频号图文正文编辑器")
        body = str(self.note or "")
        try:
            await editor.fill(body)
        except Exception:
            await editor.click()
            await page.keyboard.press("Control+A")
            await page.keyboard.press("Backspace")
            await page.keyboard.insert_text(body)
        if self.tags:
            await editor.click()
            await page.keyboard.press("Control+End")
            for tag in self.tags:
                await page.keyboard.insert_text(f"\n#{str(tag).lstrip('#')}")
                await page.keyboard.press("Space")
        tencent_logger.info(_msg("🏷️", f"图文正文和话题已填写：{len(body)} 字，{len(self.tags)} 个话题"))

    async def prepare_note_for_publish(self, page: Page) -> None:
        await self.fill_note_title_and_tags(page)
        await self.fill_note_body(page)
        await self.apply_mentions(page)
        await self.apply_collection(page)
        await self.apply_location(page)
        await self.apply_bgm(page)
        await self.apply_shop_product(page)
        await self.apply_original_statement(page)

    async def upload_note_content(self, page: Page) -> None:
        await self.switch_to_note_mode(page)
        await self.upload_note_images(page)
        await self.prepare_note_for_publish(page)

    async def upload(self, playwright: Playwright) -> None:
        tencent_logger.info(_msg("🧍", "小人先检查 cookie、图文图片和发布时间"))
        await self.validate_upload_args()
        tencent_logger.info(_msg("🥳", "图文上传前检查通过"))

        fingerprint = _fingerprint_for_account(self.account_file)
        context = await _open_account_context(
            playwright, self.account_file, fingerprint, self.headless,
        )

        try:
            page = await context.new_page()
            await self.open_upload_page(page)
            tencent_logger.info(_msg("🏃", f"小人开始搬运图文，共 {len(self.image_paths)} 张图片"))

            await self.upload_note_content(page)

            if self.publish_strategy == TENCENT_PUBLISH_STRATEGY_SCHEDULED and self.publish_date != 0:
                await self.set_schedule_time_tencent(page, self.publish_date)

            self.publish_result = await self.submit_publish(page)

            await save_account_storage_state(context, self.account_file)
            tencent_logger.success(_msg("🥳", "cookie 更新完毕"))
            return self.publish_result
        finally:
            await context.close()

    async def tencent_upload_note(self):
        async with async_playwright() as playwright:
            return await self.upload(playwright)

    async def main(self):
        return await self.tencent_upload_note()
