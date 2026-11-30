import asyncio
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from patchright.async_api import async_playwright

from conf import BASE_DIR, LOCAL_CHROME_HEADLESS
from utils.base_social_media import set_init_script
from utils.account_fingerprint import (
    fingerprint_for_storage,
    legacy_linux_fingerprint,
    save_fingerprint,
)
from utils.account_browser import persistent_account_context
from utils.log import tencent_logger, kuaishou_logger, douyin_logger, xiaohongshu_logger


async def _persist_storage_state(
    context,
    account_file,
    *,
    merge_existing: bool = False,
) -> bool:
    """Atomically save a refreshed Playwright state after a valid probe.

    WeChat can rotate cookies while the account is being checked. Closing the
    temporary context without saving those changes leaves the next probe with
    an increasingly stale session.

    The state is written **encrypted** (``secrets/<name>.enc``) — a plaintext
    cookie file is equivalent to handing over the account.  A persistence
    failure must never turn a valid account into an invalid one, so this
    returns False and the caller keeps the previous credential.
    """
    from utils.account_browser import save_account_storage_state

    path = Path(account_file)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        saved = await save_account_storage_state(
            context,
            path,
            merge_existing=merge_existing,
        )
        if not saved:
            tencent_logger.warning("[+] 保存刷新后的视频号 Cookie 失败")
        return saved
    except Exception as exc:
        tencent_logger.warning("[+] 保存刷新后的视频号 Cookie 失败: {}", exc)
        return False


@asynccontextmanager
async def browser_session(
    account_file,
    interactive_ua=False,
    locale=None,
    timezone_id=None,
    stable_fingerprint=False,
    merge_storage=False,
):
    """Open one Chromium session and always tear it down.

    Why this exists: ``async with async_playwright()`` only guarantees the
    Playwright *driver* is stopped — the Chromium process it spawned is a
    separate child process. The old code launched a browser in
    ``cookie_auth_douyin`` / ``cookie_auth_ks`` / ``cookie_auth_xhs`` and only
    closed it on one specific failure path, so every successful validation left
    an orphaned Chromium process behind. Account patrol runs every 12 hours and
    ``/getValidAccounts`` runs on demand, so those orphans accumulate until the
    box runs out of memory.

    This context manager closes the context and the browser on *every* exit
    path (success, failure, exception, cancellation).
    """
    # Older Channels sessions were issued to the Linux Chrome identity used
    # before account fingerprints existed.  Preserve that identity when a
    # legacy credential is first opened in the persistent profile.
    if interactive_ua and not fingerprint_for_storage(account_file):
        save_fingerprint(account_file, legacy_linux_fingerprint())
    async with async_playwright() as playwright:
        async with persistent_account_context(
            playwright,
            account_file,
            headless=LOCAL_CHROME_HEADLESS,
        ) as context:
            context = await set_init_script(context)
            page = await context.new_page()
            try:
                yield None, context, page
            finally:
                # Keep the portable JSON bundle current for legacy consumers,
                # while Chromium completes the authoritative IndexedDB/cache
                # update when the persistent context closes.
                await _persist_storage_state(
                    context,
                    account_file,
                    merge_existing=merge_storage,
                )


DOUYIN_UPLOAD_URL = "https://creator.douyin.com/creator-micro/content/upload"

#: 明确的登录失效文案
DOUYIN_LOGIN_TEXT = ("扫码登录", "验证码登录", "手机号登录")
#: 风控/验证文案：**不是**登录失效，不能因此把账号判死
DOUYIN_RISK_TEXT = ("安全验证", "请完成验证", "身份验证", "环境异常", "操作过于频繁")


async def probe_douyin(account_file) -> dict:
    """抖音登录态三段式判定：``expired`` / ``risk`` / ``network`` / ``alive``。

    旧实现（"等 5 秒看有没有『扫码登录』，超时即失效"）会把慢网络和风控页
    一起算成"登录失效"。账号一旦被标失效，``account_safety`` 会暂停它的
    自动化，保活不再触达 → 假死就变成真死。所以这里把三种情况拆开：

    * ``network``  页面根本没加载出来 —— 保持原状态，只记原因
    * ``risk``     出现安全验证/验证码 —— 降速，不判死
    * ``expired``  明确出现登录入口 —— 才可以判失效
    """
    result = {"alive": True, "outcome": "unchanged", "detail": ""}
    async with browser_session(account_file) as (_browser, _context, page):
        try:
            await page.goto(DOUYIN_UPLOAD_URL, wait_until="domcontentloaded", timeout=45000)
        except Exception as exc:
            douyin_logger.warning("[+] 抖音判活：页面加载失败，按环境问题处理: {}", exc)
            return {**result, "outcome": "network", "detail": f"页面加载失败: {exc}"[:200]}

        body = ""
        try:
            body = await page.locator("body").inner_text(timeout=4000)
        except Exception:
            body = ""

        if any(marker in body for marker in DOUYIN_RISK_TEXT):
            douyin_logger.warning("[+] 抖音判活：命中安全验证，按风控处理")
            return {**result, "outcome": "risk", "detail": "命中安全验证/风控文案"}

        # 三平台收拢：先走适配包判登录态，文本兜底。改版只改 yaml。
        try:
            import selector_adapters as _ad

            if await _ad.publish_step_any_visible(page, "douyin", "qrcode_marker"):
                douyin_logger.error("[+] cookie 失效，需要扫码登录")
                return {**result, "alive": False, "outcome": "expired", "detail": "出现扫码登录"}
            if await _ad.publish_step_any_visible(page, "douyin", "login_marker"):
                douyin_logger.success("[+] cookie 有效")
                return {**result, "outcome": "unchanged"}
        except Exception:
            pass

        # 文本兜底：仍然只看明确文案，超时**不再**等于失效。
        try:
            await page.get_by_text("扫码登录").wait_for(timeout=5000)
            douyin_logger.error("[+] cookie 失效，需要扫码登录")
            return {**result, "alive": False, "outcome": "expired", "detail": "出现扫码登录文案"}
        except Exception:
            pass

        if any(marker in body for marker in DOUYIN_LOGIN_TEXT):
            return {**result, "alive": False, "outcome": "expired", "detail": "页面出现登录文案"}
        douyin_logger.success("[+] cookie 有效")
        return result


async def cookie_auth_douyin(account_file):
    """兼容老接口：只返回存活与否。``network``/``risk`` 都算存活。"""
    result = await probe_douyin(account_file)
    return bool(result.get("alive"))


async def cookie_auth_tencent(account_file):
    # 视频号会话绑定设备指纹（UA）。登录窗口用的是 Linux Chrome UA，
    # 校验如果用 Playwright 默认的 HeadlessChrome UA，会被微信当成新设备
    # 踢回登录页，导致刚扫好的 cookie 被误判失效。这里必须用同一套 UA。
    async with browser_session(
        account_file,
        interactive_ua=True,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        stable_fingerprint=True,
    ) as (_browser, _context, page):
        try:
            # 访问指定的 URL
            await page.goto(
                "https://channels.weixin.qq.com/platform/post/create",
                wait_until="domcontentloaded",
            )
            # 三平台收拢：适配包先判（发表/草稿=已登录，扫码框=失效），旧逻辑兜底。
            try:
                import selector_adapters as _ad
                if await _ad.publish_step_any_visible(page, "tencent", "qrcode_marker"):
                    tencent_logger.error("[+] cookie 失效（页面出现扫码登录框）")
                    return False
                if await _ad.publish_step_any_visible(page, "tencent", "login_marker"):
                    await _persist_storage_state(_context, account_file)
                    tencent_logger.success("[+] cookie 有效")
                    return True
            except Exception:
                pass
            # cookie 失效时页面会先停在 post/create，随后由前端 JS 跳转到登录页；
            # 必须等跳转完成再判断。旧版用「微信小店」标题判断，视频号改版后
            # 首页也带该标题，会把刚扫好的有效 cookie 误判为失效。
            try:
                await page.wait_for_url("**/login.html**", timeout=8000)
                tencent_logger.error("[+] cookie 失效（页面跳转到登录页）")
                return False
            except Exception:
                pass  # 8 秒内未跳转，大概率已登录
            # 双保险：页面里出现微信扫码登录 iframe 也视为失效
            for fr in page.frames:
                if "open.weixin.qq.com/connect/qrconnect" in fr.url:
                    tencent_logger.error("[+] cookie 失效（页面出现扫码登录框）")
                    return False
            await _persist_storage_state(_context, account_file)
            tencent_logger.success("[+] cookie 有效")
            return True
        except Exception as exc:
            tencent_logger.error("[+] cookie 校验出错，按失效处理: {}", exc)
            return False


async def cookie_auth_ks(account_file):
    async with browser_session(account_file) as (_browser, _context, page):
        # 访问指定的 URL
        await page.goto("https://cp.kuaishou.com/article/publish/video")
        try:
            await page.wait_for_selector("div.names div.container div.name:text('机构服务')", timeout=5000)  # 等待5秒

            kuaishou_logger.info("[+] 等待5秒 cookie 失效")
            return False
        except Exception:
            kuaishou_logger.success("[+] cookie 有效")
            return True


async def cookie_auth_xhs(account_file):
    async with browser_session(
        account_file,
        merge_storage=True,
    ) as (_browser, _context, page):
        # 访问指定的 URL
        await page.goto("https://creator.xiaohongshu.com/creator-micro/content/upload")
        try:
            await page.wait_for_url("https://creator.xiaohongshu.com/creator-micro/content/upload", timeout=5000)
        except Exception:
            xiaohongshu_logger.error("[+] 等待5秒 cookie 失效")
            return False
        # 三平台收拢：适配包先判（扫码框=失效，发布按钮=有效），旧文本兜底。
        try:
            import selector_adapters as _ad
            if await _ad.publish_step_any_visible(page, "xiaohongshu", "qrcode_marker"):
                xiaohongshu_logger.error("[+] cookie 失效（出现登录框）")
                return False
            if await _ad.publish_step_any_visible(page, "xiaohongshu", "login_marker"):
                xiaohongshu_logger.success("[+] cookie 有效")
                return True
        except Exception:
            pass
        # 2024.06.17 抖音创作者中心改版
        if await page.get_by_text('手机号登录').count() or await page.get_by_text('扫码登录').count():
            xiaohongshu_logger.error("[+] 等待5秒 cookie 失效")
            return False
        else:
            xiaohongshu_logger.success("[+] cookie 有效")
            return True


async def check_cookie(type, file_path):
    match type:
        # 小红书
        case 1:
            return await cookie_auth_xhs(Path(BASE_DIR / "cookiesFile" / file_path))
        # 视频号
        case 2:
            return await cookie_auth_tencent(Path(BASE_DIR / "cookiesFile" / file_path))
        # 抖音
        case 3:
            return await cookie_auth_douyin(Path(BASE_DIR / "cookiesFile" / file_path))
        # 快手
        case 4:
            return await cookie_auth_ks(Path(BASE_DIR / "cookiesFile" / file_path))
        case 5:
            from uploader.weibo_uploader.main import cookie_auth as weibo_cookie_auth
            return await weibo_cookie_auth(str(Path(BASE_DIR / "cookiesFile" / file_path)))
        case 6:
            from uploader.baijiahao_uploader.main import cookie_auth as baijiahao_cookie_auth
            return await baijiahao_cookie_auth(str(Path(BASE_DIR / "cookiesFile" / file_path)))
        # ---- 2026-11-30 扩矩阵：适配器早就在 uploader/ 下，补齐判活入口 ----
        case 7:
            from uploader.hupu_uploader.main import cookie_auth as hupu_cookie_auth
            return await hupu_cookie_auth(str(Path(BASE_DIR / "cookiesFile" / file_path)))
        case 8:
            from uploader.youtube_uploader.main import cookie_auth as youtube_cookie_auth
            return await youtube_cookie_auth(str(Path(BASE_DIR / "cookiesFile" / file_path)))
        case 9:
            from uploader.tk_uploader.main import cookie_auth as tiktok_cookie_auth
            return await tiktok_cookie_auth(str(Path(BASE_DIR / "cookiesFile" / file_path)))
        case 10:
            from uploader.alipay_uploader.main import cookie_auth as alipay_cookie_auth
            return await alipay_cookie_auth(str(Path(BASE_DIR / "cookiesFile" / file_path)))
        case _:
            return False


@asynccontextmanager
async def _account_probe_lease(lease_key: str):
    """Acquire the blocking SQLite account lease without stalling asyncio.

    The worker only waits for and owns the lease. The platform check itself
    stays on the caller's event loop so all shared Chromium shards and browser
    objects continue to be used from one consistent asyncio runtime.
    """
    if not lease_key:
        yield
        return

    from utils.account_serial import account_serial

    loop = asyncio.get_running_loop()
    acquired = loop.create_future()
    release = threading.Event()

    def _complete(result=None, error: BaseException | None = None) -> None:
        try:
            loop.call_soon_threadsafe(
                _set_future, acquired, result, error,
            )
        except RuntimeError:
            # The caller event loop has already closed during shutdown.
            pass

    def _hold_lease() -> None:
        try:
            with account_serial(lease_key, timeout=600):
                _complete()
                release.wait()
        except BaseException as exc:
            _complete(error=exc)

    worker = threading.Thread(
        target=_hold_lease,
        name=f"account-probe-lease-{lease_key[-12:]}",
        daemon=True,
    )
    worker.start()
    try:
        await acquired
        yield
    finally:
        release.set()


def _set_future(future, result=None, error: BaseException | None = None) -> None:
    if future.done():
        return
    if error is not None:
        future.set_exception(error)
    else:
        future.set_result(result)


async def check_cookies_concurrently(
    accounts, max_concurrent: int = 4, serial_platforms=(2,)
) -> dict:
    """Validate several accounts in parallel.

    Each account check launches its own Chromium and waits several seconds, so
    doing them one after another makes ``/getValidAccounts`` take N * ~8s and
    blocks a waitress worker thread the whole time. Running them concurrently
    caps the wait at roughly one account's duration.

    ``accounts`` accepts ``(platform_type, file_path)`` pairs for compatibility,
    or ``(platform_type, file_path, lease_key)`` triples. Application callers
    pass the same account key used by publishing, DM and comments so a health
    probe cannot rewrite credentials while that account is publishing. The
    blocking SQLite lease wait runs in a worker thread and therefore does not
    stall the caller's event loop.

    Returns ``{index: bool}`` with one entry per input row.

    例外：``serial_platforms``（默认视频号）**串行**校验。
    视频号的后台会话绑定同一个微信 wxuin，同一时刻多开会被微信判定为
    "环境异常"并把会话挤下线——现象就是三个视频号同时校验时互相判死，
    刷新一次又变正常（状态来回跳）。串行后每个会话独占，判定才稳定。
    """
    source_rows = list(accounts)
    if not source_rows:
        return {}
    rows = []
    for row in source_rows:
        platform_type, file_path = row[0], row[1]
        lease_key = str(row[2] or "").strip() if len(row) > 2 else ""
        rows.append((platform_type, file_path, lease_key))
    serial = set(serial_platforms or ())
    limit = max(1, min(int(max_concurrent or 1), len(rows)))
    semaphore = asyncio.Semaphore(limit)

    async def _check_once(platform_type, file_path, lease_key):
        async with _account_probe_lease(lease_key):
            return await check_cookie(platform_type, file_path)

    async def _one(
        index: int, platform_type, file_path, lease_key
    ) -> tuple[int, bool]:
        async with semaphore:
            try:
                alive = await _check_once(platform_type, file_path, lease_key)
            except Exception:
                # 校验过程异常（浏览器启动失败、页面加载超时）时重试一次，
                # 避免把服务器临时繁忙当成账号失效。
                try:
                    alive = await _check_once(platform_type, file_path, lease_key)
                except Exception:
                    alive = False
            return index, bool(alive)

    serial_rows = [(i, row) for i, row in enumerate(rows) if row[0] in serial]
    parallel_rows = [(i, row) for i, row in enumerate(rows) if row[0] not in serial]

    results: dict[int, bool] = {}
    # 串行组：一次只开一个浏览器，绝不并发同平台会话
    for index, row in serial_rows:
        index, alive = await _one(index, row[0], row[1], row[2])
        results[index] = alive

    if parallel_rows:
        done = await asyncio.gather(
            *(
                _one(index, row[0], row[1], row[2])
                for index, row in parallel_rows
            ),
            return_exceptions=False,
        )
        results.update({index: alive for index, alive in done})
    return results
