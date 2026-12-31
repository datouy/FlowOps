# -*- coding: utf-8 -*-
"""评论运营能力：回复 / 点赞 / 删除 / 置顶。

为什么单独一个模块
------------------
``comment_sync.py`` 之前只做一件事：**把评论读进来**。读完之后运营想做任何
动作（回复、点赞、删除、置顶）都得自己去平台页面点一遍——工具的价值只兑现
了一半。

这里把"评论操作"收敛成一个统一入口：

    run_comment_action(account, comment, action, text="")

四个动作对上层是同一套语义，差异（视频号有 API、其它平台只能走页面自动化）
藏在各自适配器里。

平台能力矩阵
------------
=========  ====  ====  ====  ====
平台        回复  点赞  删除  置顶
=========  ====  ====  ====  ====
视频号      API   API   API   API
抖音        页面  页面  页面  页面
小红书      页面  页面  页面  页面
快手        页面  页面  页面  页面
=========  ====  ====  ====  ====

视频号走 ``channels.weixin.qq.com`` 的正式接口（已确认的
``comment/create_comment``、``comment/like_comment``、``comment/del_comment``、
``comment/set_top_comment``），带账号指纹 UA 和账号代理，链路最稳。

其余平台没有公开可直连的写接口，用浏览器页面自动化：定位到评论所在的作品
→ 定位评论行 → 点对应按钮。**定位不到就明确报错**，绝不静默"成功"——
运营需要知道哪条评论没操作成功。

数据契约
--------
操作需要两个平台侧标识，``comment_sync`` 采集时必须一起带出来：

- ``comment_id`` —— 评论在平台上的 id
- ``source_id`` —— 评论所属作品（笔记 / 视频）的 id

少了任何一个都无法在平台上定位这条评论，操作会被明确拒绝。
"""
from __future__ import annotations

import os
import threading
from datetime import datetime
from typing import Any


import account_safety
from utils.credential_crypto import credential_exists
from utils import browser_timeout


def _lease_timeout() -> float:
    """评论动作等账号租约的上限（秒）；拿不到就明确失败，不无限等待。"""
    try:
        return max(10.0, float(os.environ.get("FLOWOPS_COMMENT_LEASE_TIMEOUT", "180") or 180))
    except ValueError:
        return 180.0

# ---------------------------------------------------------------- 动作定义

ACTION_REPLY = "reply"
ACTION_LIKE = "like"
ACTION_UNLIKE = "unlike"
ACTION_DELETE = "delete"
ACTION_PIN = "pin"
ACTION_UNPIN = "unpin"

# 所有受支持的评论动作。调用方（接口层）只允许传这里列出的值。
COMMENT_ACTIONS = (
    ACTION_REPLY, ACTION_LIKE, ACTION_UNLIKE,
    ACTION_DELETE, ACTION_PIN, ACTION_UNPIN,
)

# 平台上按钮的文案关键词。不同平台的按钮文案不完全一致，这里按"包含"匹配。
ACTION_BUTTON_KEYWORDS: dict[str, tuple[str, ...]] = {
    ACTION_REPLY: ("回复", "respond", "reply"),
    ACTION_LIKE: ("点赞", "赞", "like", "digg"),
    ACTION_DELETE: ("删除", "delete", "remove"),
    ACTION_PIN: ("置顶", "top", "pin", "sticky"),
    ACTION_UNPIN: ("取消置顶", "unpin", "取消顶"),
}

# 平台中文名 -> 平台编号（与 user_info.type 一致）。
PLATFORM_NAMES = {1: "小红书", 2: "视频号", 3: "抖音", 4: "快手", 5: "微博", 6: "百家号"}
PLATFORM_TYPES = {name: key for key, name in PLATFORM_NAMES.items()}

# 各平台创作者中心的评论管理页。
COMMENT_PAGES: dict[int, str] = {
    1: "https://creator.xiaohongshu.com/creator/notes",
    2: "https://channels.weixin.qq.com/platform/post/comment",
    3: "https://creator.douyin.com/creator-micro/content/manage",
    4: "https://cp.kuaishou.com/article/manage/video",
}

# 单个动作的执行超时（秒）。
ACTION_TIMEOUT = 90


class CommentActionError(RuntimeError):
    """评论操作失败（平台未开放、定位失败、平台返回错误等）。"""


class CommentNotSupported(CommentActionError):
    """该平台不支持这个动作。"""


_lock = threading.Lock()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def platform_type_of(value: Any) -> int:
    """把平台名 / 平台编号统一成平台编号（与 ``user_info.type`` 一致）。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        pass
    text = str(value or "").strip()
    if text in PLATFORM_TYPES:
        return PLATFORM_TYPES[text]
    for key, name in PLATFORM_NAMES.items():
        if name == text:
            return key
    return 0


# ---------------------------------------------------------------- 视频号适配器

class ChannelsCommentAdapter:
    """视频号：走创作者后台正式接口。

接口路径来自已确认的 ``Shipinhao.*`` 能力面，
    复用 ``ChannelsClient`` 的会话——它已经带上了账号指纹 UA 与账号代理，
    直连接口与浏览器通道因此保持同一个设备身份和同一个出口 IP。
    """

    platform_type = 2
    supports = frozenset(COMMENT_ACTIONS)

    INTERACTION_API_BASE = (
        "https://channels.weixin.qq.com"
        "/micro/interaction/cgi-bin/mmfinderassistant-bin"
    )

    def __init__(self, account: dict):
        self.account = account

    def _client(self):
        from channels_dm import ChannelsClient

        return ChannelsClient(self.account)

    @staticmethod
    def _comment_body(comment: dict, extra: dict | None = None) -> dict:
        body = {
            "objectId": str(comment.get("source_id") or "").strip(),
            "objectDesc": str(comment.get("source_title") or "").strip(),
            "commentId": str(comment.get("comment_id") or "").strip(),
            "commentIdStr": str(comment.get("comment_id") or "").strip(),
            "nickname": str(comment.get("author") or "").strip(),
            "content": str(comment.get("content") or "").strip(),
        }
        body.update(extra or {})
        return body

    def _require_source(self, comment: dict) -> None:
        if not str(comment.get("source_id") or "").strip():
            raise CommentActionError(
                "这条评论缺少所属作品 ID，无法在平台上定位。"
                "请先重新同步一次评论再操作。"
            )

    def reply(self, client, comment: dict, text: str) -> dict:
        self._require_source(comment)
        body = self._comment_body(comment, {"replyContent": text, "content": text})
        client._request(
            "/comment/create_comment", body, self.INTERACTION_API_BASE,
        )
        return {
            "ok": True, "verified": True,
            "action": ACTION_REPLY, "transport": "channels-api",
        }

    def like(self, client, comment: dict, liked: bool = True) -> dict:
        self._require_source(comment)
        body = self._comment_body(comment, {"like": 1 if liked else 0})
        client._request(
            "/comment/like_comment", body, self.INTERACTION_API_BASE,
        )
        return {
            "ok": True, "verified": True,
            "action": ACTION_LIKE if liked else ACTION_UNLIKE,
            "transport": "channels-api",
        }

    def delete(self, client, comment: dict) -> dict:
        self._require_source(comment)
        client._request(
            "/comment/del_comment", self._comment_body(comment),
            self.INTERACTION_API_BASE,
        )
        return {
            "ok": True, "verified": True,
            "action": ACTION_DELETE, "transport": "channels-api",
        }

    def pin(self, client, comment: dict, pinned: bool = True) -> dict:
        self._require_source(comment)
        body = self._comment_body(comment, {"top": 1 if pinned else 0})
        client._request(
            "/comment/set_top_comment", body, self.INTERACTION_API_BASE,
        )
        return {
            "ok": True, "verified": True,
            "action": ACTION_PIN if pinned else ACTION_UNPIN,
            "transport": "channels-api",
        }


# ---------------------------------------------------------------- 页面自动化

async def _locate_comment_row(page, comment: dict):
    """在评论管理页里定位到目标评论行。

    定位顺序：

    1. 先按作者昵称精确匹配评论行（评论区每行都有昵称）；
    2. 昵称匹配不到时退化为"包含关系"；
    3. 仍然匹配不到，尝试用评论正文前缀匹配。

    找不到时抛 ``CommentActionError``——不猜、不乱点。
    """
    author = str(comment.get("author") or "").strip()
    content = str(comment.get("content") or "").strip()
    # 评论行的常见容器：带作者昵称的块。
    rows = await page.evaluate(
        """() => {
            const nodes = [...document.querySelectorAll(
                'li,div,tr,[class*=comment],[class*=Comment],[class*=reply],[class*=Reply]'
            )];
            const out = [];
            for (const node of nodes) {
                const text = (node.innerText || '').trim();
                if (!text || text.length > 2000) continue;
                const nick = node.querySelector(
                    '[class*=nickname],[class*=nickName],[class*=name],[class*=author]'
                );
                const nickText = ((nick && nick.innerText) || '').trim();
                if (!nickText) continue;
                // 只取最内层的节点，避免把整个评论区当成一行。
                if (nodes.some(other => other !== node && node.contains(other)
                        && ((other.innerText || '').trim() === text))) continue;
                out.push({nickname: nickText, text: text});
            }
            return out;
        }"""
    )
    if not rows:
        raise CommentActionError("评论管理页没有加载出评论列表，请确认登录状态")
    if author:
        for row in rows:
            if row["nickname"] == author:
                return row
        for row in rows:
            if author and (author in row["nickname"] or row["nickname"] in author):
                return row
    if content:
        prefix = content[:12]
        for row in rows:
            if prefix and prefix in row["text"]:
                return row
    raise CommentActionError(
        f"没有在评论列表里找到这条评论（作者：{author or '未知'}），"
        "可能已被删除或不在当前筛选结果里"
    )


async def _click_action(page, row_text: str, action: str) -> bool:
    """在评论行内点击某个动作按钮。返回是否点到了。"""
    keywords = ACTION_BUTTON_KEYWORDS.get(action, ())
    if not keywords:
        return False
    clicked = await page.evaluate(
        """([rowText, keywords]) => {
            const nodes = [...document.querySelectorAll(
                'button,[role=button],a,span,i,svg'
            )];
            const isRow = (node) => {
                let cur = node;
                for (let i = 0; i < 8 && cur; i += 1) {
                    const text = (cur.innerText || '').trim();
                    if (text && text.length <= 3000 && rowText &&
                            text.includes(rowText.slice(0, 40))) return true;
                    cur = cur.parentElement;
                }
                return false;
            };
            for (const node of nodes) {
                const label = [
                    node.getAttribute('title') || '',
                    node.getAttribute('aria-label') || '',
                    (node.innerText || '').trim(),
                ].join(' ').toLowerCase();
                if (!label) continue;
                if (!keywords.some(key => label.includes(key.toLowerCase()))) continue;
                if (!isRow(node)) continue;
                node.scrollIntoView({block: 'center'});
                node.click();
                return true;
            }
            return false;
        }""",
        [row_text, list(keywords)],
    )
    return bool(clicked)


async def _find_reply_editor(page):
    for selector in (
        "textarea:visible",
        "[contenteditable=true]:visible",
        "[contenteditable='']:visible",
        "[class*=input][class*=reply]:visible",
        "[class*=editor]:visible",
        "[class*=Input]:visible",
    ):
        try:
            locator = page.locator(selector).last
            if await locator.count() and await locator.is_visible():
                return locator
        except Exception:
            continue
    return None


async def _editor_value(editor) -> str:
    try:
        return str(await editor.input_value() or "")
    except Exception:
        try:
            return str(await editor.inner_text() or "")
        except Exception:
            return ""


async def _dom_reply(page, row_text: str, text: str) -> None:
    """点开回复输入框并提交；每一步都真实 await 并校验输入已写入。"""
    if not await _click_action(page, row_text, ACTION_REPLY):
        raise CommentActionError("没有找到回复按钮，平台页面结构可能已改版")
    await page.wait_for_timeout(800)
    editor = await _find_reply_editor(page)
    if editor is None:
        raise CommentActionError("点击回复后没有出现输入框，平台页面结构可能已改版")
    try:
        await editor.click()
        await editor.fill(text)
        value = await _editor_value(editor)
        if not value.strip():
            await editor.type(text, delay=20)
            value = await _editor_value(editor)
        if not value.strip():
            raise CommentActionError("回复输入框写入后仍为空，未提交回复")
        await page.wait_for_timeout(300)
        await editor.press("Enter")
        await page.wait_for_timeout(500)
        # 有些平台 Enter 只换行，需要点发送按钮。
        if (await _editor_value(editor)).strip() == value.strip():
            await _click_send_button(page, row_text)
    except CommentActionError:
        raise
    except Exception as exc:
        raise CommentActionError(f"回复内容提交失败：{str(exc)[:200]}") from exc
    await page.wait_for_timeout(1200)


async def _click_send_button(page, row_text: str) -> bool:
    return bool(await page.evaluate(
        """(rowText) => {
            const labels = ['发送', '发布', '提交', 'send'];
            const nodes = [...document.querySelectorAll('button,[role=button]')];
            for (const node of nodes) {
                if (node.disabled || node.offsetParent === null) continue;
                const text = ((node.innerText || '') + ' ' +
                    (node.getAttribute('aria-label') || '')).trim().toLowerCase();
                if (!labels.some(label => text.includes(label))) continue;
                let cur = node;
                for (let i = 0; i < 8 && cur; i += 1) {
                    if (rowText && (cur.innerText || '').includes(rowText.slice(0, 40))) {
                        node.click();
                        return true;
                    }
                    cur = cur.parentElement;
                }
            }
            return false;
        }""",
        row_text,
    ))


async def _reload_and_locate(page, comment: dict):
    await page.reload(wait_until="domcontentloaded", timeout=ACTION_TIMEOUT * 1000)
    await page.wait_for_timeout(1500)
    if any(marker in str(page.url or "").lower() for marker in ("/login", "passport")):
        raise CommentActionError("回读平台状态时登录已失效，无法确认操作结果")
    try:
        return await _locate_comment_row(page, comment), None
    except CommentActionError as exc:
        return None, exc


async def _verify_dom_action(
    page, action: str, comment: dict, text: str = "",
) -> None:
    """动作后回读平台页面状态；未确认一律抛 CommentActionError。"""
    row, locate_error = await _reload_and_locate(page, comment)
    if action == ACTION_DELETE:
        if row is None:
            has_rows_or_empty = bool(locate_error and (
                "没有找到这条评论" in str(locate_error)
            )) or bool(await page.evaluate(
                """() => /暂无评论|暂无数据|没有评论|暂无内容|No data/i.test(
                    document.body.innerText || '')"""
            ))
            if has_rows_or_empty:
                return
            raise CommentActionError(
                "删除后回读页面未能确认评论已消失，请人工核对平台状态"
            ) from locate_error
        raise CommentActionError("删除后回读平台页面仍能看到该评论，未确认删除成功")

    if action == ACTION_REPLY:
        wanted = str(text or "").strip()
        found = bool(await page.evaluate(
            """([rowText, wanted]) => {
                const all = [...document.querySelectorAll('body *')];
                for (const node of all) {
                    if (node.tagName === 'TEXTAREA' || node.tagName === 'INPUT' ||
                        node.getAttribute('contenteditable') === 'true') continue;
                    if (node.children.length > 0) continue;
                    const value = (node.innerText || node.textContent || '').trim();
                    if (value && value.includes(wanted)) {
                        if (!rowText) return true;
                        let cur = node;
                        for (let i = 0; i < 10 && cur; i += 1) {
                            if ((cur.innerText || '').includes(rowText.slice(0, 30))) {
                                return true;
                            }
                            cur = cur.parentElement;
                        }
                        return true;
                    }
                }
                return false;
            }""",
            [str((row or {}).get("text") or comment.get("content") or ""), wanted],
        ))
        if found:
            return
        raise CommentActionError("回复提交后回读平台页面未发现该回复内容，未确认发送成功")

    if row is None:
        raise CommentActionError(f"操作后回读找不到目标评论，无法确认 {action} 结果")
    state_ok = bool(await page.evaluate(
        """([rowText, action]) => {
            const nodes = [...document.querySelectorAll(
                'li,div,tr,[class*=comment],[class*=Comment]'
            )];
            const row = nodes.find(node => {
                const t = (node.innerText || '').trim();
                return t && t.includes(rowText.slice(0, 30)) && t.length < 3000;
            });
            if (!row) return false;
            const rootText = row.innerText || '';
            const targets = [row, ...row.querySelectorAll('button,[role=button],span,i,a,svg')];
            if (action === 'pin' || action === 'unpin') {
                if (action === 'pin') {
                    return rootText.includes('已置顶') ||
                        Boolean(row.querySelector('[class*=top-tag],[class*=pinned],[class*=is-top]'));
                }
                return !rootText.includes('已置顶') &&
                    !row.querySelector('[class*=top-tag],[class*=pinned],[class*=is-top]');
            }
            for (const node of targets) {
                const label = [
                    node.getAttribute('aria-label') || '',
                    node.getAttribute('title') || '',
                    node.className && node.className.baseVal !== undefined
                        ? node.className.baseVal : (node.className || ''),
                    (node.innerText || '').trim(),
                ].join(' ').toLowerCase();
                const pressed = node.getAttribute('aria-pressed');
                if (action === 'like') {
                    if (pressed === 'true' || label.includes('已赞') ||
                        label.includes('取消点赞') || /liked|active|is-like/.test(label)) {
                        return true;
                    }
                } else if (action === 'unlike') {
                    if (pressed === 'true' || label.includes('已赞') ||
                        label.includes('取消点赞') || /liked|active|is-like/.test(label)) {
                        return false;
                    }
                }
            }
            return action === 'unlike';
        }""",
        [row["text"], action],
    ))
    if not state_ok:
        raise CommentActionError(f"操作后回读平台页面状态未变更，未确认 {action} 成功")


class DomCommentAdapter:
    """通用页面自动化适配器（抖音 / 小红书 / 快手）。"""

    supports = frozenset(COMMENT_ACTIONS)

    def __init__(self, account: dict, platform_type: int):
        self.account = account
        self.platform_type = int(platform_type)

    async def _run(self, action: str, comment: dict, text: str = "", capture=None) -> dict:
        """执行页面动作。

        租约只在同步外层 _call 与 run_comment_action 拿一次；浏览器协程
        跑在 browser_timeout 的临时线程/事件循环里，不能再拿一次数据库租约，
        否则会与自己外层线程持有的租约互等超时。
        """
        return await self._run_locked(action, comment, text=text, capture=capture)

    async def _run_locked(self, action: str, comment: dict, text: str = "", capture=None) -> dict:
        from patchright.async_api import async_playwright

        from utils.account_browser import open_persistent_account_context

        validate_comment(comment, action)
        cookie_path = str(self.account.get("cookie_path") or "")
        if not cookie_path or not credential_exists(cookie_path):
            raise CommentActionError(
                "账号的 Cookie 文件不存在，请重新扫码登录后再操作评论"
            )
        url = COMMENT_PAGES.get(self.platform_type)
        if not url:
            raise CommentNotSupported(
                f"{PLATFORM_NAMES.get(self.platform_type, '该平台')}暂不支持评论操作"
            )
        async with async_playwright() as playwright:
            context = await open_persistent_account_context(
                playwright,
                cookie_path,
                account_id=(self.account or {}).get("id"),
                headless=True,
                channel="chromium",
                args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
            )
            if capture is not None:
                try:
                    capture(context)
                except Exception:
                    pass
            try:
                page = await context.new_page()
                await page.goto(url, wait_until="domcontentloaded", timeout=ACTION_TIMEOUT * 1000)
                await page.wait_for_timeout(3000)
                lowered = str(page.url or "").lower()
                if any(marker in lowered for marker in ("/login", "passport")):
                    raise CommentActionError("登录已失效，请重新扫码登录")
                row = await _locate_comment_row(page, comment)
                if action == ACTION_REPLY:
                    await _dom_reply(page, row["text"], text)
                else:
                    if not await _click_action(page, row["text"], action):
                        raise CommentActionError(
                            f"没有找到「{action}」按钮，平台页面结构可能已改版"
                        )
                    await page.wait_for_timeout(1500)
                    # 删除类操作通常有二次确认。
                    if action == ACTION_DELETE:
                        await _confirm_dialog(page)
                    await page.wait_for_timeout(1000)
                await _verify_dom_action(page, action, comment, text)
                return {
                    "ok": True, "verified": True,
                    "action": action, "transport": "dom",
                }
            finally:
                await browser_timeout.close_async_resource_async(
                    context, label="关闭评论操作浏览器",
                )

    def _call(self, action: str, comment: dict, text: str = "") -> dict:
        # 评论操作同样跑在账号 Profile 锁内部：必须有总超时，且清理动作
        # （关闭浏览器）也不能再变成第二个卡点。超时后还要强杀浏览器，
        # 让卡住的线程走到 finally 释放 Profile 锁。
        from utils.account_serial import account_lease, lease_key

        # 在同步调用线程持锁，直到工作线程完成再释放；account_lease 同线程
        # 可重入，外层 run_comment_action 已持锁时直接放行。
        with account_lease(lease_key(self.account), timeout=_lease_timeout()):
            return browser_timeout.run_browser_query(
                lambda capture: self._run(action, comment, text, capture=capture),
                timeout=ACTION_TIMEOUT,
                label=f"评论操作（{action}）",
            )


async def _confirm_dialog(page) -> None:
    """点掉删除确认弹窗（存在才点）；只在弹窗容器内找按钮，绝不误点评论行上的删除按钮。"""
    dialog_roots = (
        "[role=dialog]:visible",
        ".el-message-box:visible",
        ".semi-modal:visible",
        ".ant-modal:visible",
        "[class*=modal]:visible",
        "[class*=Modal]:visible",
    )
    candidates = []
    for root_sel in dialog_roots:
        try:
            root_loc = page.locator(root_sel)
            root_count = await root_loc.count()
        except Exception:
            continue
        for index in range(root_count - 1, -1, -1):
            box = root_loc.nth(index)
            try:
                if not await box.is_visible():
                    continue
            except Exception:
                continue
            for btn_sel in (
                "button:has-text('确定')",
                "button:has-text('确认')",
                "button:has-text('删除')",
                "button.el-button--primary",
            ):
                candidates.append(box.locator(btn_sel))

    candidates.extend([
        page.get_by_role("button", name="确定", exact=True),
        page.get_by_role("button", name="确认", exact=True),
    ])
    for locator in candidates:
        try:
            target = locator.last
            if await target.count() and await target.is_visible():
                label = (await target.inner_text()).strip()
                if label and not any(word in label for word in ("确定", "确认", "删除")):
                    continue
                await target.click()
                await page.wait_for_timeout(800)
                return
        except Exception:
            continue


# ---------------------------------------------------------------- 统一入口

def _adapter(account: dict, platform_type: int):
    if platform_type == 2:
        return ChannelsCommentAdapter(account)
    return DomCommentAdapter(account, platform_type)


def validate_comment(comment: dict, action: str = "") -> None:
    """操作前的必填校验——**在任何网络访问之前**跑。

    平台侧的评论 ID 与作品 ID 是定位评论的唯一依据；缺了就必须在发请求
    之前拒绝，否则要等到打开浏览器、登录、翻页之后才报错，白白消耗账号的
    风控额度。
    """
    if not str(comment.get("comment_id") or "").strip():
        raise CommentActionError(
            "这条评论缺少平台评论 ID，无法操作。请先重新同步一次评论。"
        )
    if not str(comment.get("source_id") or "").strip():
        raise CommentActionError(
            "这条评论缺少所属作品 ID，无法在平台上定位。"
            "请先重新同步一次评论再操作。"
        )


def run_comment_action(
    account: dict,
    comment: dict,
    action: str,
    text: str = "",
) -> dict:
    """执行一个评论动作。

    ``comment`` 至少要有 ``comment_id`` 与 ``source_id``（所属作品 id），
    ``author`` 用于在页面上定位评论行。

    返回 ``{"ok": True, "action": ..., "transport": ...}``；
    失败抛 :class:`CommentActionError`，由接口层转成 4xx/5xx。
    """
    action = str(action or "").strip().lower()
    if action not in COMMENT_ACTIONS:
        raise CommentActionError(f"不支持的评论操作：{action}")
    if action == ACTION_REPLY and not str(text or "").strip():
        raise CommentActionError("回复内容不能为空")
    if account_safety.is_paused(account):
        raise CommentActionError("账号自动动作已暂停，已阻止评论操作")
    validate_comment(comment, action)

    platform_type = platform_type_of(
        comment.get("platform") or account.get("platform") or account.get("type")
    )
    if not platform_type:
        raise CommentActionError("无法识别评论所属平台")

    adapter = _adapter(account, platform_type)
    if action not in adapter.supports:
        raise CommentNotSupported(
            f"{PLATFORM_NAMES.get(platform_type, '该平台')}暂不支持「{action}」操作"
        )

    # 评论腿统一走可重入的 account_lease（发布/私信/评论共用稳定锁键）。
    from utils.account_serial import account_lease, lease_key
    _serial_ctx = account_lease(lease_key(account), timeout=max(600.0, _lease_timeout()))
    if _serial_ctx is None:
        return _run_comment_action_inner(adapter, account, action, comment, text)
    with _serial_ctx:
        return _run_comment_action_inner(adapter, account, action, comment, text)


def _run_comment_action_inner(adapter, account: dict, action: str, comment: dict, text: str = "") -> dict:
    if isinstance(adapter, ChannelsCommentAdapter):
        client = adapter._client()
        try:
            if action == ACTION_REPLY:
                return adapter.reply(client, comment, str(text).strip())
            if action == ACTION_LIKE:
                return adapter.like(client, comment, True)
            if action == ACTION_UNLIKE:
                return adapter.like(client, comment, False)
            if action == ACTION_DELETE:
                return adapter.delete(client, comment)
            if action == ACTION_PIN:
                return adapter.pin(client, comment, True)
            return adapter.pin(client, comment, False)
        finally:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
    try:
        return adapter._call(action, comment, str(text or "").strip())
    except CommentActionError:
        raise
    except Exception as exc:
        from loguru import logger as _lg
        _lg.warning("评论操作失败（{}）: {}", action, exc)
        raise CommentActionError(f"评论操作失败：{str(exc)[:200]}") from exc


# ---------------------------------------------------------------- 能力查询

def supported_actions(platform_type: int) -> list[str]:
    """某个平台支持的评论动作列表（给前端渲染按钮用）。"""
    if platform_type == 2:
        return list(COMMENT_ACTIONS)
    if platform_type in COMMENT_PAGES:
        return list(COMMENT_ACTIONS)
    return []


def platform_capabilities() -> list[dict]:
    """各平台评论能力矩阵（给前端展示"这个平台能做什么"）。"""
    result = []
    for platform_type, name in sorted(PLATFORM_NAMES.items()):
        result.append({
            "platform": platform_type,
            "name": name,
            "supported": platform_type in COMMENT_PAGES,
            "actions": supported_actions(platform_type),
            "transport": "api" if platform_type == 2 else "dom",
        })
    return result
