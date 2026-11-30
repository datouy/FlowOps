# -*- coding: utf-8 -*-
"""发布数据回流：抓取创作者后台内容数据，并匹配到发布记录。"""
from __future__ import annotations

import asyncio
import html as html_lib
import json
import re
import threading
import time
import traceback
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from loguru import logger
from patchright.async_api import async_playwright

import access_scope
import runtime_guard
from conf import BASE_DIR, LOCAL_CHROME_HEADLESS
from utils.base_social_media import set_init_script
from utils.account_browser import open_persistent_account_context
from utils.credential_crypto import credential_exists, resolve_credential_path
from db_utils import connect, record_schema_version

DB = Path(BASE_DIR / 'db' / 'publish_jobs.db')
MAIN_DB = Path(BASE_DIR / 'db' / 'database.db')
COOKIE_DIR = Path(BASE_DIR / 'cookiesFile')
PLATFORM_NAMES = {1: '小红书', 2: '视频号', 3: '抖音', 4: '快手', 5: '微博', 6: '百家号', 7: '虎扑', 8: 'YouTube', 9: 'TikTok', 10: '支付宝生活号'}

_lock = threading.Lock()
_STATS_SUMMARY_CACHE = {}
_STATS_SUMMARY_CACHE_TTL = 20.0
_stats_started = False
_state = {
    'running': False,
    'started_at': None,
    'finished_at': None,
    'last_result': None,
    'error': None,
}


def get_conn():
    return connect(DB, timeout=30)


def _db_prepare():
    with get_conn() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS content_stats (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            record_id INTEGER,
            platform INTEGER NOT NULL,
            account TEXT DEFAULT '',
            content_key TEXT,
            title TEXT DEFAULT '',
            plays INTEGER DEFAULT 0,
            likes INTEGER DEFAULT 0,
            comments INTEGER DEFAULT 0,
            collects INTEGER DEFAULT 0,
            shares INTEGER DEFAULT 0,
            followers INTEGER DEFAULT 0,
            published_at TEXT DEFAULT '',
            raw TEXT DEFAULT '',
            fetched_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )''')
        columns = {r['name'] for r in c.execute('PRAGMA table_info(content_stats)').fetchall()}
        for name, definition in {
            'content_key': 'TEXT',
            'published_at': "TEXT DEFAULT ''",
            'followers': 'INTEGER DEFAULT 0',
        }.items():
            if name not in columns:
                c.execute(f'ALTER TABLE content_stats ADD COLUMN {name} {definition}')
        c.execute('CREATE INDEX IF NOT EXISTS idx_content_stats_record ON content_stats(record_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_content_stats_key ON content_stats(content_key)')
        # content_key 唯一化：同一内容每次回流只保留一行最新快照。
        # 先清理历史重复行（保留 id 最大的一行），再建唯一索引。
        _dedupe_content_stats(c)
        c.execute(
            'CREATE UNIQUE INDEX IF NOT EXISTS idx_content_stats_key_unique '
            f'ON content_stats(content_key) WHERE {CONTENT_KEY_PRESENT}'
        )
        record_schema_version(c, "stats_reflow", 1)


# content_key 有效的条件。它同时用在唯一索引、部分索引的 UPSERT
# 冲突目标和去重 SQL 里，必须三处完全一致，SQLite 才能匹配上索引。
CONTENT_KEY_PRESENT = "content_key IS NOT NULL AND content_key != ''"


def _dedupe_content_stats(c):
    """删除 content_key 相同的历史重复行，只保留最新的一条。

    旧版 ``_save_stats`` 是无条件 INSERT，每次回流都会给同一内容加一行。
    这里在建立唯一索引之前先把重复行清掉，否则唯一索引建不上。
    """
    try:
        c.execute(f'''DELETE FROM content_stats WHERE id NOT IN (
            SELECT MAX(id) FROM content_stats
            WHERE {CONTENT_KEY_PRESENT}
            GROUP BY content_key
        ) AND {CONTENT_KEY_PRESENT}''')
    except Exception as exc:
        # 去重失败不应该阻塞启动，索引会在下次迁移时补上；
        # 但必须留日志——建不上唯一索引会让 UPSERT 静默退化成"每次插新行"
        logger.warning('content_stats 去重失败，唯一索引可能未建立: {}', exc)


def _account_rows():
    if not MAIN_DB.exists():
        return []
    conn = connect(MAIN_DB)
    try:
        import account_safety
        if not account_safety.ensure_schema(BASE_DIR):
            logger.warning('账号表结构不可用，跳过数据回流账号读取')
            return []
        rows = [dict(r) for r in conn.execute(
            'SELECT id,type,userName,filePath,status,automation_paused,pause_until,'
            'pause_reason,pause_updated_at FROM user_info ORDER BY id'
        ).fetchall()]
        return rows
    finally:
        conn.close()


def _account_cookie(account: dict | None, platform: int) -> Path | None:
    import account_safety

    if not account or not account.get('filePath') or account_safety.is_paused(account):
        return None
    if int(account.get('type') or platform or 0) != int(platform):
        return None
    path = resolve_credential_path(COOKIE_DIR / str(account['filePath']))
    if path:
        return path
    return None


def _account_identifiers(account: dict) -> set[str]:
    """Return every persisted name that can identify an account."""
    file_path = str(account.get('filePath') or '')
    return {
        str(value).strip()
        for value in (
            account.get('id'),
            account.get('userName'),
            file_path,
            Path(file_path).name,
        )
        if str(value or '').strip()
    }


def _is_alive_account(account: dict | None) -> bool:
    """失效账号是否视为有效。

    只有 ``status == 0（异常/登录失效）`` 才算失效，需要全局隐藏。
    ``status`` 缺失（老测试数据）或 ``-1（验证中）`` 都视为有效，
    避免校验抖动时数据来回跳。
    """
    if not account:
        return False
    if account.get('status') is None:
        return True
    try:
        return int(account.get('status')) != 0
    except (TypeError, ValueError):
        return True


def _current_account_keys(account_rows: list[dict] | None = None) -> set[tuple[int, str]]:
    rows = _account_rows() if account_rows is None else account_rows
    return {
        (int(row.get('type') or 0), identifier)
        for row in rows
        if _is_alive_account(row)
        for identifier in _account_identifiers(row)
    }


def filter_current_account_rows(
    rows: list[dict], account_rows: list[dict] | None = None
) -> list[dict]:
    """Keep statistics owned by accounts that still exist in account management."""
    keys = _current_account_keys(account_rows)
    return [
        row for row in rows
        if (int(row.get('platform') or 0), str(row.get('account') or '').strip()) in keys
    ]


def _record_accounts(
    record: dict, account_rows: list[dict] | None = None
) -> list[dict]:
    entries = []
    for raw in str(record.get('accounts') or '').split(','):
        raw = raw.strip()
        if raw:
            entries.append(raw)
    rows = _account_rows() if account_rows is None else account_rows
    # 失效账号全局隐藏：只认存活账号，已失效的不再匹配。
    rows = [r for r in rows if _is_alive_account(r)]
    record_platform = int(record.get('type') or 0)
    if record_platform:
        rows = [row for row in rows if int(row.get('type') or 0) == record_platform]
    by_id = {int(r['id']): r for r in rows}
    by_path = {str(r.get('filePath') or ''): r for r in rows}
    by_name = {Path(str(r.get('filePath') or '')).name: r for r in rows}
    result = []
    for entry in entries:
        account = by_id.get(int(entry)) if entry.isdigit() else None
        if not account:
            account = by_path.get(entry) or by_name.get(Path(entry).name)
        if account and account not in result:
            result.append(account)
    # An explicit cookie that no longer matches an account is an orphaned
    # record. It must never fall back to whichever account now occupies the
    # same platform slot.
    if not entries:
        result = list(rows)
    return result


def filter_current_account_records(
    records: list[dict], account_rows: list[dict] | None = None
) -> list[dict]:
    """Hide publish audit rows whose recorded accounts no longer exist."""
    rows = _account_rows() if account_rows is None else account_rows
    return [record for record in records if _record_accounts(record, rows)]


def filter_current_account_jobs(
    jobs: list[dict], account_rows: list[dict] | None = None
) -> list[dict]:
    """Hide queued jobs and schedule entries owned by deleted accounts."""
    normalized = []
    for job in jobs:
        item = dict(job)
        raw_accounts = item.get("accounts")
        if not raw_accounts and item.get("account_list"):
            raw_accounts = item.get("account_list")
        if not raw_accounts and item.get("account"):
            raw_accounts = item.get("account")
        if isinstance(raw_accounts, (list, tuple, set)):
            raw_accounts = ",".join(str(value) for value in raw_accounts)
        elif isinstance(raw_accounts, str) and raw_accounts.startswith("["):
            try:
                parsed = json.loads(raw_accounts)
                if isinstance(parsed, list):
                    raw_accounts = ",".join(str(value) for value in parsed)
            except (TypeError, ValueError):
                pass
        item["accounts"] = str(raw_accounts or "")
        normalized.append(item)
    return filter_current_account_records(normalized, account_rows)


def clear_account_stats(platform: int, account_name: str) -> int:
    """Remove derived statistics when an account is deleted."""
    account_name = str(account_name or '').strip()
    if not platform or not account_name:
        return 0
    _db_prepare()
    with get_conn() as c:
        cursor = c.execute(
            'DELETE FROM content_stats WHERE platform=? AND account=?',
            (int(platform), account_name),
        )
        removed = max(0, int(cursor.rowcount or 0))
    if removed:
        _STATS_SUMMARY_CACHE.clear()
    return removed


def _to_int(value: Any) -> int:
    if value is None or isinstance(value, bool):
        return int(value or 0)
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().replace(',', '').replace('+', '')
    if not text or text in {'-', '--', '暂无'}:
        return 0
    multiplier = 1
    if text.endswith('万'):
        multiplier, text = 10000, text[:-1]
    elif text.endswith('亿'):
        multiplier, text = 100000000, text[:-1]
    text = re.sub(r'[^0-9.]', '', text)
    try:
        return int(float(text or 0) * multiplier)
    except Exception:
        return 0


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    for fmt in (
        '%Y年%m月%d日 %H:%M', '%Y年%m月%d日',
        '%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d',
        '%Y/%m/%d %H:%M:%S', '%Y/%m/%d %H:%M', '%Y/%m/%d',
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _normalize_title(value: Any) -> str:
    text = str(value or '').lower()
    return re.sub(r'[^0-9a-z\u4e00-\u9fff]+', '', text)[:160]


def _extract_topics(value: Any) -> set[str]:
    """从标题、正文或话题列表里提取统一的纯文本话题名。"""
    values = value if isinstance(value, (list, tuple, set)) else [value]
    topics = set()
    for item in values:
        text = str(item or '')
        matches = re.findall(r'#([^#\s]{1,40})', text)
        if not matches and text and not text.startswith('#'):
            matches = [text]
        for match in matches:
            topic = re.sub(
                r'[^0-9a-z\u4e00-\u9fff]+', '', match, flags=re.IGNORECASE
            )
            if len(topic) >= 2:
                topics.add(topic)
    return topics


def _content_topics(row: dict) -> list[str]:
    topics = _extract_topics(row.get('title'))
    raw = row.get('raw')
    if raw:
        try:
            payload = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict):
            for key in ('description', 'desc', 'body', 'content'):
                topics.update(_extract_topics(payload.get(key)))
            for key in ('topics', 'tags', 'tag_list', 'tagList'):
                topics.update(_extract_topics(payload.get(key)))
    return sorted(topics)


def _title_score(record_title: str, content_title: str) -> float:
    left = _normalize_title(record_title)
    right = _normalize_title(content_title)
    if not left or not right:
        return 0.0
    ratio = SequenceMatcher(None, left, right).ratio()
    if left in right or right in left:
        ratio = max(ratio, min(len(left), len(right)) / max(len(left), len(right)))
    return ratio


def _item_from_dict(item: dict) -> dict | None:
    """把不同平台 API 的字段名归一成一套指标。"""
    title = (
        item.get('title') or item.get('display_title') or item.get('desc')
        or item.get('description') or item.get('caption')
    )
    description = (
        item.get('description') or item.get('desc') or item.get('body')
        or item.get('content')
    )
    if not title:
        return None
    interact = item.get('interact') if isinstance(item.get('interact'), dict) else {}
    stats = item.get('statistics') if isinstance(item.get('statistics'), dict) else {}
    metrics = item.get('metrics') if isinstance(item.get('metrics'), dict) else {}
    extra = item.get('extra') if isinstance(item.get('extra'), dict) else {}

    def pick(*keys):
        for key in keys:
            for source in (interact, stats, metrics, extra, item):
                if key in source and source[key] is not None:
                    return source[key]
        return 0

    plays = pick('play_count', 'playCount', 'view_count', 'viewCount', 'read_count', 'watch_count', 'exposure_count')
    likes = pick(
        'like_count', 'likeCount', 'liked_count', 'likedCount', 'digg_count',
        # 小红书创作后台列表接口使用短字段名。
        'likes',
    )
    comments = pick('comment_count', 'commentCount', 'comments_count', 'comments')
    collects = pick(
        'collect_count', 'collectCount', 'collected_count', 'fav_count',
        'collected',
    )
    shares = pick(
        'share_count', 'shareCount', 'shared_count', 'forward_count', 'shares',
    )
    followers = pick('follow_count', 'fans_count', 'new_fans', 'follower_count')
    if not any(_to_int(v) for v in (plays, likes, comments, collects, shares)):
        return None
    published = (
        item.get('publish_time') or item.get('create_time') or item.get('created_at')
        or item.get('post_time') or item.get('time')
    )
    if isinstance(published, (int, float)) and published > 1000000000:
        try:
            published = datetime.fromtimestamp(published).strftime('%Y-%m-%d %H:%M:%S')
        except Exception:
            published = ''
    item_id = (
        item.get('id') or item.get('note_id') or item.get('aweme_id')
        or item.get('object_id') or item.get('item_id') or title
    )
    return {
        'id': str(item_id),
        'title': str(title)[:200],
        'description': str(description or '')[:6000],
        'topics': sorted(_extract_topics(
            item.get('topics') or item.get('tag_list') or item.get('tagList')
        )),
        'plays': _to_int(plays),
        'likes': _to_int(likes),
        'comments': _to_int(comments),
        'collects': _to_int(collects),
        'shares': _to_int(shares),
        'followers': _to_int(followers),
        'published_at': str(published or ''),
        '_xsec_token': str(item.get('xsec_token') or ''),
        '_xsec_source': str(item.get('xsec_source') or ''),
    }


def _walk_json(value: Any, output: list[dict], depth: int = 0):
    if depth > 8:
        return
    if isinstance(value, dict):
        item = _item_from_dict(value)
        if item:
            output.append(item)
        for child in value.values():
            if isinstance(child, (dict, list)):
                _walk_json(child, output, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _walk_json(child, output, depth + 1)


def _dedupe_items(items: list[dict]) -> list[dict]:
    seen = set()
    result = []
    for item in items:
        key = (item.get('id'), item.get('title'), item.get('published_at'))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


async def _collect_dom_items(page) -> list[dict]:
    """API 结构变化时的兜底：从内容列表卡片上的可见文字读取指标。"""
    blocks = await page.evaluate('''() => {
        const labels = ['播放', '观看', '点赞', '评论', '收藏', '分享', '涨粉'];
        const nodes = [...document.querySelectorAll('li,article,[class*=card],[class*=item],[class*=row],[class*=content]')];
        const candidates = nodes.filter(node => {
            const text = node.innerText || '';
            const count = labels.filter(label => text.includes(label)).length;
            return count >= 2 && text.length > 8 && text.length < 2500;
        });
        const deepest = candidates.filter(node => !candidates.some(other =>
            other !== node && node.contains(other) && other.innerText.trim() !== node.innerText.trim()
        ));
        const seen = new Set();
        return deepest.map(node => node.innerText.trim()).filter(text => {
            if (seen.has(text)) return false;
            seen.add(text);
            return true;
        }).slice(0, 80);
    }''')
    result = []
    date_pattern = re.compile(r'20\d{2}[年/-]\d{1,2}[月/-]\d{1,2}')
    ignored = {'播放', '观看', '点赞', '评论', '收藏', '分享', '涨粉', '已发布', '审核中', '未通过'}
    for text in blocks:
        lines = [line.strip() for line in str(text).splitlines() if line.strip()]
        if not lines:
            continue
        metrics = {}
        for index, line in enumerate(lines):
            label = next((label for label in ignored if label in line), None)
            if not label:
                continue
            value = line.replace(label, '', 1).strip()
            if not value and index + 1 < len(lines):
                value = lines[index + 1]
            if re.search(r'\d', value):
                metrics[label] = value
        if len(metrics) < 2:
            continue
        published_at = ''
        for line in lines:
            match = date_pattern.search(line)
            if match:
                published_at = match.group(0)
                break
        title = ''
        for line in lines:
            if len(line) < 3 or line in ignored or date_pattern.search(line):
                continue
            if any(label in line for label in ignored) or re.fullmatch(r'[\d.%+\-色现赞万]+', line):
                continue
            title = line
            break
        if not title:
            continue
        result.append({
            'id': f'{title}|{published_at}',
            'title': title[:200],
            'plays': _to_int(metrics.get('播放') or metrics.get('观看')),
            'likes': _to_int(metrics.get('点赞')),
            'comments': _to_int(metrics.get('评论')),
            'collects': _to_int(metrics.get('收藏')),
            'shares': _to_int(metrics.get('分享')),
            'followers': _to_int(metrics.get('涨粉')),
            'published_at': published_at,
        })
    return _dedupe_items(result)


async def _collect_api_items(
    page,
    url: str,
    wait_ms: int = 10000,
    auto_scroll: bool = False,
) -> list[dict]:
    responses = []

    def on_response(response):
        ctype = (response.headers or {}).get('content-type', '')
        if 'json' not in ctype:
            return
        lowered = response.url.lower()
        if not any(k in lowered for k in ('content', 'note', 'post', 'video', 'manage', 'list', 'aweme')):
            return
        responses.append(response)

    page.on('response', on_response)
    await page.goto(url, wait_until='domcontentloaded', timeout=90000)
    await page.wait_for_timeout(wait_ms)
    if auto_scroll:
        # 小红书笔记管理页首批只加载 10 条，继续滚动才会请求 page=1、2…。
        # 以接口响应数和页面滚动状态连续不变作为结束条件，避免写死页数。
        last_signature = None
        stable_rounds = 0
        for _ in range(20):
            page_state = await page.evaluate('''() => {
                window.scrollTo(0, document.body.scrollHeight);
                const scrollers = [
                    ...document.querySelectorAll(
                        '.notes-container,.content,.panel,.d-tabs-pane,[class*=scroll]'
                    )
                ];
                for (const element of scrollers) {
                    if (element.scrollHeight > element.clientHeight) {
                        element.scrollTop = element.scrollHeight;
                    }
                }
                return {
                    height: document.documentElement.scrollHeight,
                    cards: document.querySelectorAll('.note-card').length,
                };
            }''')
            await page.wait_for_timeout(800)
            signature = (len(responses), page_state.get('height'), page_state.get('cards'))
            if signature == last_signature:
                stable_rounds += 1
                if stable_rounds >= 2:
                    break
            else:
                stable_rounds = 0
                last_signature = signature
    items = []
    for response in responses[-40:]:
        try:
            data = await response.json()
            _walk_json(data, items)
        except Exception:
            continue
    items = _dedupe_items(items)
    if not items:
        items = await _collect_dom_items(page)
    return items


def _meta_description(markup: str) -> str:
    """读取公开笔记页面里的正文摘要，兼容 meta 属性顺序。"""
    patterns = (
        re.compile(
            r'<meta\b[^>]*(?:name|property)=["\'](?:description|og:description)["\']'
            r'[^>]*content=["\'](.*?)["\'][^>]*>',
            re.IGNORECASE | re.DOTALL,
        ),
        re.compile(
            r'<meta\b[^>]*content=["\'](.*?)["\'][^>]*'
            r'(?:name|property)=["\'](?:description|og:description)["\'][^>]*>',
            re.IGNORECASE | re.DOTALL,
        ),
    )
    for pattern in patterns:
        match = pattern.search(markup or '')
        if match:
            return html_lib.unescape(match.group(1)).strip()
    return ''


async def _enrich_xhs_topics(request_context, items: list[dict]) -> list[dict]:
    """用列表里的 xsec_token 打开公开笔记，补齐正文话题。"""
    candidates = [
        item for item in items
        if item.get('id') and item.get('_xsec_token')
    ]
    if not candidates:
        for item in items:
            item.pop('_xsec_token', None)
            item.pop('_xsec_source', None)
        return items

    semaphore = asyncio.Semaphore(4)
    completed = 0

    async def enrich(item):
        nonlocal completed
        note_id = str(item.get('id') or '')
        query = urlencode({
            'xsec_token': item.get('_xsec_token') or '',
            'xsec_source': item.get('_xsec_source') or 'pc_creatormng',
        })
        url = f'https://www.xiaohongshu.com/explore/{note_id}?{query}'
        async with semaphore:
            try:
                response = await request_context.get(url, timeout=30000)
                try:
                    if response.status != 200:
                        return
                    description = _meta_description(await response.text())
                finally:
                    await response.dispose()
            except Exception as exc:
                logger.debug('小红书笔记详情读取失败 {}: {}', note_id, exc)
                return
        if not description:
            return
        topics = sorted(_extract_topics(description))
        item['description'] = description[:6000]
        item['topics'] = topics
        raw = {}
        if item.get('raw'):
            try:
                existing = json.loads(item['raw'])
                if isinstance(existing, dict):
                    raw.update(existing)
            except (TypeError, ValueError):
                pass
        raw['description'] = description[:6000]
        raw['topics'] = topics
        item['raw'] = json.dumps(raw, ensure_ascii=False)
        if topics:
            completed += 1

    await asyncio.gather(*(enrich(item) for item in candidates))
    for item in items:
        item.pop('_xsec_token', None)
        item.pop('_xsec_source', None)
    logger.info(
        '小红书详情回填完成：尝试 {} 条，识别到话题 {} 条',
        len(candidates), completed,
    )
    return items


async def _fetch_douyin(account: dict | None, platform: int) -> list[dict]:
    from utils.log import douyin_logger
    cookie = _account_cookie(account, platform)
    if not cookie:
        return []
    async with async_playwright() as p:
        context = await open_persistent_account_context(
            p,
            cookie,
            account_id=(account or {}).get('id'),
            headless=LOCAL_CHROME_HEADLESS,
            channel='chromium',
            args=['--no-sandbox', '--disable-blink-features=AutomationControlled'],
        )
        context = await set_init_script(context)
        page = await context.new_page()
        try:
            last_error = None
            for attempt in range(2):
                try:
                    await page.goto(
                        'https://creator.douyin.com/creator-micro/content/manage',
                        wait_until='domcontentloaded', timeout=90000,
                    )
                    try:
                        await page.wait_for_selector(
                            '[class^=video-card-content-]',
                            state='attached',
                            timeout=25000,
                        )
                    except Exception:
                        pass
                    await page.wait_for_timeout(2000)
                    raw = await page.evaluate('''() => {
                        const cards = [...document.querySelectorAll('[class^=video-card-]')].filter(c =>
                            c.querySelector('[class^=metric-container-]') && c.querySelector('[class^=info-time-]'));
                        return cards.map(card => {
                            const metrics = {};
                            for (const m of card.querySelectorAll('[class^=metric-item-]')) {
                                const label = m.querySelector('[class^=metric-label-]')?.textContent?.trim();
                                const value = m.querySelector('[class^=metric-value-]')?.textContent?.trim();
                                if (label && value && !(label in metrics)) metrics[label] = value;
                            }
                            return {
                                title: card.querySelector('[class^=info-title-text-]')?.textContent?.trim() || '',
                                time: card.querySelector('[class^=info-time-]')?.textContent?.trim() || '',
                                status: card.querySelector('[class^=info-status-]')?.textContent?.trim() || '',
                                metrics,
                            };
                        });
                    }''')
                    items = []
                    for row in raw:
                        metrics = row.get('metrics') or {}
                        title = row.get('title') or ''
                        if not title:
                            continue
                        items.append({
                            'id': f"{title}|{row.get('time', '')}",
                            'title': title,
                            'plays': _to_int(metrics.get('播放')),
                            'likes': _to_int(metrics.get('点赞')),
                            'comments': _to_int(metrics.get('评论')),
                            'collects': _to_int(metrics.get('收藏')),
                            'shares': _to_int(metrics.get('分享')),
                            'followers': _to_int(metrics.get('吸粉量')),
                            'published_at': row.get('time') or '',
                            'status': row.get('status') or '',
                            'raw': json.dumps(metrics, ensure_ascii=False),
                        })
                    items = _dedupe_items(items)
                    if items:
                        return items
                    last_error = RuntimeError('no content cards rendered')
                except Exception as exc:
                    last_error = exc
                if attempt == 0:
                    await page.wait_for_timeout(2000)
            douyin_logger.warning('抖音数据回流抓取失败: ' + str(last_error)[:300])
            return []
        finally:
            await context.close()


async def _fetch_xhs(account: dict | None, platform: int) -> list[dict]:
    from utils.log import xiaohongshu_logger
    cookie = _account_cookie(account, platform)
    if not cookie:
        return []
    async with async_playwright() as p:
        context = await open_persistent_account_context(
            p,
            cookie,
            account_id=(account or {}).get('id'),
            headless=LOCAL_CHROME_HEADLESS,
            channel='chromium',
        )
        context = await set_init_script(context)
        page = await context.new_page()
        try:
            items = await _collect_api_items(
                page,
                'https://creator.xiaohongshu.com/new/note-manager',
                3000,
                auto_scroll=True,
            )
            return await _enrich_xhs_topics(context.request, items)
        except Exception:
            xiaohongshu_logger.warning('小红书数据回流抓取失败: ' + traceback.format_exc()[-300:])
            return []
        finally:
            await context.close()


async def _fetch_tencent(account: dict | None, platform: int) -> list[dict]:
    from utils.log import tencent_logger
    cookie = _account_cookie(account, platform)
    if not cookie:
        return []
    async with async_playwright() as p:
        context = await open_persistent_account_context(
            p,
            cookie,
            account_id=(account or {}).get('id'),
            headless=LOCAL_CHROME_HEADLESS,
            channel='chromium',
        )
        context = await set_init_script(context)
        page = await context.new_page()
        try:
            return await _collect_api_items(page, 'https://channels.weixin.qq.com/platform/post/list', 10000)
        except Exception:
            tencent_logger.warning('视频号数据回流抓取失败: ' + traceback.format_exc()[-300:])
            return []
        finally:
            await context.close()


async def _fetch_kuaishou(account: dict | None, platform: int) -> list[dict]:
    from utils.log import kuaishou_logger
    cookie = _account_cookie(account, platform)
    if not cookie:
        return []
    async with async_playwright() as p:
        context = await open_persistent_account_context(
            p,
            cookie,
            account_id=(account or {}).get('id'),
            headless=LOCAL_CHROME_HEADLESS,
            channel='chromium',
        )
        context = await set_init_script(context)
        page = await context.new_page()
        try:
            return await _collect_api_items(page, 'https://cp.kuaishou.com/article/manage/video', 10000)
        except Exception:
            kuaishou_logger.warning('快手数据回流抓取失败: ' + traceback.format_exc()[-300:])
            return []
        finally:
            await context.close()


FETCHERS = {1: _fetch_xhs, 2: _fetch_tencent, 3: _fetch_douyin, 4: _fetch_kuaishou}


def _match_items(record: dict, items: list[dict], used_keys: set[str]) -> list[dict]:
    record_time = _parse_time(record.get('finished_at') or record.get('created_at'))
    file_count = max(1, len([x for x in str(record.get('files') or '').split(',') if x.strip()]))
    ranked = []
    for item in items:
        key = str(item.get('id') or f"{item.get('title')}|{item.get('published_at')}")
        if key in used_keys:
            continue
        title_score = _title_score(record.get('title') or '', item.get('title') or '')
        item_time = _parse_time(item.get('published_at'))
        hours = abs((item_time - record_time).total_seconds()) / 3600 if item_time and record_time else 24 * 30
        ranked.append((title_score, -hours, item, key))
    ranked.sort(reverse=True, key=lambda x: (x[0], x[1]))
    if not ranked or ranked[0][0] < 0.46:
        return []
    best_score = ranked[0][0]
    matched = []
    for score, _neg_hours, item, key in ranked:
        if len(matched) >= file_count or score < max(0.46, best_score - 0.12):
            break
        used_keys.add(key)
        matched.append(item)
    return matched


def _save_stats(
    platform: int,
    account: dict | None,
    items: list[dict],
    record_id: int | None = None,
):
    """把抓取到的内容数据写入 content_stats。

    历史实现是无条件 INSERT。每回流一次，同一条内容就多一行快照——
    表会无限膨胀，而所有查询（schedule_ops / ops_center / stats_reflow）
    都要靠 ``MAX(id) GROUP BY content_key`` 子查询去重，既慢又容易漏。

    现在改成 UPSERT：``content_key`` 相同就更新那一行，不再插入新行。
    这样 content_stats 里每条内容只有一行"最新快照"，
    查询可以直接按 content_key 取，不用再套子查询去重。

    为了兼容已有的历史数据，``_db_prepare`` 会先把重复行清理掉
    （保留 id 最大的一行），再建立唯一索引。
    """
    if not items:
        return 0
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    account_name = str((account or {}).get('userName') or (account or {}).get('id') or '')
    saved = 0
    with get_conn() as c:
        for item in items:
            content_key = f"{platform}:{account_name}:{item.get('id') or item.get('title')}"
            c.execute('''INSERT INTO content_stats
                (record_id, platform, account, content_key, title, plays, likes, comments,
                 collects, shares, followers, published_at, raw, fetched_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(content_key) WHERE content_key IS NOT NULL AND content_key != ''
                DO UPDATE SET
                    record_id=COALESCE(excluded.record_id, content_stats.record_id),
                    title=excluded.title,
                    plays=excluded.plays,
                    likes=excluded.likes,
                    comments=excluded.comments,
                    collects=excluded.collects,
                    shares=excluded.shares,
                    followers=excluded.followers,
                    published_at=excluded.published_at,
                    raw=COALESCE(NULLIF(excluded.raw, ''), content_stats.raw),
                    fetched_at=excluded.fetched_at''', (
                record_id, platform, account_name, content_key, item.get('title', ''),
                item.get('plays', 0), item.get('likes', 0), item.get('comments', 0),
                item.get('collects', 0), item.get('shares', 0), item.get('followers', 0),
                item.get('published_at', ''), item.get('raw', ''), now,
            ))
            saved += 1
    if saved:
        _STATS_SUMMARY_CACHE.clear()
    return saved


def _set_state(**kwargs):
    with _lock:
        _state.update(kwargs)


def run_stats_reflow_once() -> dict:
    _db_prepare()
    _set_state(running=True, started_at=time.strftime('%Y-%m-%d %H:%M:%S'), error=None)
    result = {'platforms': {}, 'saved': 0, 'matched': 0, 'history': 0, 'unmatched': 0}
    try:
        with get_conn() as c:
            records = [dict(r) for r in c.execute(
                "SELECT * FROM publish_records WHERE status='success' ORDER BY id DESC LIMIT 200"
            ).fetchall()]

        # 即使还没有发布记录，也先回流账号下的历史作品，让看板立即可用。
        # 失效账号不再回流：Cookie 已失效，抓到的数据也是错的，还会污染看板。
        sources = {}
        import account_safety

        for account in _account_rows():
            if not _is_alive_account(account) or account_safety.is_paused(account):
                continue
            platform = int(account.get('type') or 0)
            cookie = COOKIE_DIR / str(account.get('filePath') or '')
            if platform in FETCHERS and credential_exists(cookie):
                sources[(platform, int(account['id']))] = account

        record_sources = []
        for record in reversed(records):
            platform = int(record.get('type') or 0)
            if platform not in FETCHERS:
                continue
            for account in _record_accounts(record):
                source_key = (platform, int((account or {}).get('id') or 0))
                if (
                    account and _is_alive_account(account)
                    and not account_safety.is_paused(account)
                ):
                    sources[source_key] = account
                record_sources.append((record, source_key, account))

        cache = {}
        for source_key, account in sources.items():
            platform = source_key[0]
            try:
                cache[source_key] = asyncio.run(FETCHERS[platform](account, platform))
            except Exception as exc:
                traceback.print_exc()
                if account and int(account.get('id') or 0):
                    try:
                        account_safety.pause_on_risk(
                            int(account.get('id') or 0), str(exc),
                            base_dir=BASE_DIR,
                        )
                    except Exception:
                        pass
                cache[source_key] = []
            platform_result = result['platforms'].setdefault(str(platform), {
                'name': PLATFORM_NAMES.get(platform, str(platform)),
                'fetched': 0, 'saved': 0, 'matched': 0, 'history': 0,
            })
            platform_result['fetched'] += len(cache[source_key])

        used_by_source = {}
        for record, source_key, account in record_sources:
            platform = int(record.get('type') or 0)
            items = cache.get(source_key, [])
            used = used_by_source.setdefault(source_key, set())
            matched = _match_items(record, items, used)
            saved = _save_stats(platform, account, matched, int(record['id']))
            result['saved'] += saved
            result['matched'] += saved
            if not saved:
                result['unmatched'] += 1
            platform_result = result['platforms'].setdefault(str(platform), {
                'name': PLATFORM_NAMES.get(platform, str(platform)),
                'fetched': 0, 'saved': 0, 'matched': 0, 'history': 0,
            })
            platform_result['saved'] += saved
            platform_result['matched'] += saved

        # 没有关联到发布记录的历史作品也保留快照，供看板分析。
        for source_key, items in cache.items():
            platform = source_key[0]
            used = used_by_source.setdefault(source_key, set())
            remaining = [
                item for item in items
                if str(item.get('id') or f"{item.get('title')}|{item.get('published_at')}") not in used
            ]
            saved = _save_stats(platform, sources.get(source_key), remaining)
            result['saved'] += saved
            result['history'] += saved
            platform_result = result['platforms'].setdefault(str(platform), {
                'name': PLATFORM_NAMES.get(platform, str(platform)),
                'fetched': 0, 'saved': 0, 'matched': 0, 'history': 0,
            })
            platform_result['saved'] += saved
            platform_result['history'] += saved

        # 每天留一份累计快照，周报才能算"本期增量"而不是终身累计。
        try:
            import daily_metrics

            result['snapshots'] = daily_metrics.snapshot()
        except Exception as exc:  # 快照失败不影响回流主流程
            logger.warning("写每日指标快照失败: {}", exc)
            result['snapshots'] = 0

        result['finished_at'] = time.strftime('%Y-%m-%d %H:%M:%S')
        _set_state(running=False, finished_at=result['finished_at'], last_result=result, error=None)
        return result
    except Exception as exc:
        _set_state(running=False, finished_at=time.strftime('%Y-%m-%d %H:%M:%S'), error=str(exc))
        raise


def start_stats_reflow() -> bool:
    with _lock:
        if _state['running']:
            return False
        _state['running'] = True

    def _runner():
        try:
            run_stats_reflow_once()
        except Exception:
            traceback.print_exc()

    threading.Thread(target=_runner, daemon=True).start()
    return True


def start_stats_loop(interval_hours: int = 24):
    global _stats_started
    with _lock:
        if _stats_started:
            return
        _stats_started = True

    def _loop():
        runtime_guard.beat('stats-reflow')
        _generation = runtime_guard.current_generation('stats-reflow')
        while True:
            if not runtime_guard.is_current('stats-reflow', _generation):
                return
            try:
                run_stats_reflow_once()
                runtime_guard.beat('stats-reflow')
            except Exception as exc:
                runtime_guard.beat('stats-reflow', ok=False, error=str(exc))
                traceback.print_exc()
            time.sleep(max(1, interval_hours) * 3600)

    threading.Thread(target=_loop, daemon=True).start()


def restart_stats_loop(interval_hours: int = 24) -> None:
    """线程死掉后重新拉起数据回流（看门狗用）。"""
    global _stats_started
    with _lock:
        _stats_started = False
    logger.warning("重新拉起数据回流线程")
    start_stats_loop(interval_hours)


def stats_status() -> dict:
    with _lock:
        return dict(_state)


# ---------------------------------------------------------------- 月度趋势

def monthly_trend(months: int = 6) -> dict:
    """按月汇总发布量、播放、互动，给出统一月度趋势。

    月度趋势：每个月一行，包含发布条数、成功条数、播放、点赞、
    评论、收藏、涨粉，以及环比增长率。
    """
    months = max(1, min(int(months or 6), 24))
    accounts = access_scope.filter_accounts(_account_rows())
    now = datetime.now()
    first_month = now.replace(day=1)
    # 回退 (months - 1) 个月。
    for _ in range(months - 1):
        first_month = (first_month - timedelta(days=1)).replace(day=1)
    since = first_month.strftime('%Y-%m-%d 00:00:00')

    with get_conn() as c:
        jobs = [
            dict(row) for row in c.execute(
                "SELECT type,status,title,created_at,finished_at FROM jobs "
                "WHERE created_at>=? ORDER BY id",
                (since,),
            ).fetchall()
        ]
        stats_rows = [
            dict(row) for row in c.execute(
                "SELECT platform,account,content_key,plays,likes,comments,collects,"
                "shares,followers,published_at,fetched_at FROM content_stats "
                "WHERE content_key IS NOT NULL AND content_key!=''"
            ).fetchall()
        ]
    jobs = filter_current_account_jobs(jobs, accounts) if accounts else jobs
    stats_rows = filter_current_account_rows(stats_rows, accounts) if accounts else stats_rows

    def _month_key(value: Any) -> str:
        parsed = _parse_time(value)
        return parsed.strftime('%Y-%m') if parsed else ''

    buckets: dict[str, dict] = {}
    for offset in range(months):
        # 从 first_month 往后推 offset 个月。
        year = first_month.year + (first_month.month - 1 + offset) // 12
        month = (first_month.month - 1 + offset) % 12 + 1
        key = f"{year:04d}-{month:02d}"
        buckets[key] = {
            'month': key,
            'jobs': 0,
            'success': 0,
            'failed': 0,
            'contents': 0,
            'plays': 0,
            'likes': 0,
            'comments': 0,
            'collects': 0,
            'shares': 0,
            'followers': 0,
        }

    for job in jobs:
        key = _month_key(job.get('created_at'))
        bucket = buckets.get(key)
        if bucket is None:
            continue
        bucket['jobs'] += 1
        status = str(job.get('status') or '')
        if status in ('success', 'partial_success'):
            bucket['success'] += 1
        elif status in ('failed', 'rejected'):
            bucket['failed'] += 1

    for row in stats_rows:
        key = _month_key(row.get('published_at') or row.get('fetched_at'))
        bucket = buckets.get(key)
        if bucket is None:
            continue
        bucket['contents'] += 1
        for metric in ('plays', 'likes', 'comments', 'collects', 'shares', 'followers'):
            bucket[metric] += int(row.get(metric) or 0)

    series = [buckets[key] for key in sorted(buckets.keys())]
    # 环比增长率。
    for index, bucket in enumerate(series):
        if index == 0:
            bucket['plays_growth'] = None
            bucket['jobs_growth'] = None
            continue
        previous = series[index - 1]
        for metric, growth_key in (('plays', 'plays_growth'), ('jobs', 'jobs_growth')):
            base = int(previous.get(metric) or 0)
            current = int(bucket.get(metric) or 0)
            bucket[growth_key] = (
                round((current - base) / base * 100, 1) if base else None
            )
        bucket['avg_plays'] = (
            round(bucket['plays'] / bucket['contents'], 1) if bucket['contents'] else 0
        )
    if series:
        series[0]['avg_plays'] = (
            round(series[0]['plays'] / series[0]['contents'], 1)
            if series[0]['contents'] else 0
        )
    return {'months': months, 'series': series}


def _empty_funnel_stages() -> list[dict]:
    """空漏斗的阶段骨架（私信库不可用时返回）。"""
    return [
        {'stage': 'received', 'name': '收到私信', 'count': 0, 'rate': 0.0},
        {'stage': 'high_intent', 'name': '高意向', 'count': 0, 'rate': 0.0},
        {'stage': 'replied', 'name': '已回复', 'count': 0, 'rate': 0.0},
        {'stage': 'lead', 'name': '沉淀线索', 'count': 0, 'rate': 0.0},
        {'stage': 'converted', 'name': '成交', 'count': 0, 'rate': 0.0},
    ]


def _contacts_in_window(contact_rows: list[dict], since: str) -> set[int]:
    """挑出落在时间窗口内的联系人 id。

    用 ``last_message_at``（最后一条消息时间）判断，没有就用 ``created_at``。
    两个字段都为空的老数据按"在窗口内"处理——宁可多算一个线索，
    也不能让历史线索凭空消失。
    """
    result: set[int] = set()
    for row in contact_rows or []:
        try:
            contact_id = int(row.get('id') or 0)
        except (TypeError, ValueError):
            continue
        if not contact_id:
            continue
        stamp = str(row.get('last_message_at') or row.get('created_at') or '').strip()
        if not stamp or stamp >= since:
            result.add(contact_id)
    return result


def conversion_funnel(days: int = 30) -> dict:
    """成交漏斗：从私信到线索到成交。

    阶段：

    1. 收到私信 —— 窗口内有来信的**客户数**
    2. 识别为高意向 —— 其中被标记为 high 的客户数
    3. 已回复 —— 其中收到过已发送回复的客户数
    4. 沉淀为线索 —— 其中 segment 落在线索类的客户数
    5. 成交 —— 其中 segment 为 converted 的客户数

    **两个关键约束**（之前的实现都踩了）：

    * **数据来源必须走私信库**。``messages`` / ``dm_contacts`` 都住在
      ``ops_center.db``，而本模块的 ``get_conn()`` 指向 ``publish_jobs.db``。
      之前这里直接用发布库连接去查私信表，接口必然抛
      ``OperationalError: no such table: messages``——漏斗看板完全打不开。

    * **五级必须同一个单位（客户数）且逐级收敛**。之前"收到私信 / 高意向"
      统计的是**消息条数**，"已回复 / 线索 / 成交"统计的是**客户数**，
      拿消息条数当分母算客户数，转化率会冒出 218% 这种数字，运营完全无法
      解读。现在统一按客户统计，并让后一级严格包含于前一级。
    """
    days = max(1, min(int(days or 30), 365))
    since = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')
    try:
        import dm_ops

        scope_sql, scope_args = dm_ops.account_scope_sql("m.platform", "m.account")
        dm_conn = dm_ops.get_conn
    except Exception:
        scope_sql, scope_args = "", []
        dm_conn = None
    if dm_conn is None:
        # 私信模块不可用时给出空漏斗，而不是让接口 500。
        return {'days': days, 'stages': _empty_funnel_stages()}
    # 联系人侧也要按账号范围过滤：私信表用 (platform, account) 标识发信账号。
    # 单独取一份 scope SQL（列名不带 m. 别名），不能靠字符串替换。
    try:
        contact_scope_sql, contact_scope_args = dm_ops.account_scope_sql(
            "platform", "account")
    except Exception:
        contact_scope_sql, contact_scope_args = "", []
    with dm_conn() as c:
        rows = [
            dict(row) for row in c.execute(
                "SELECT m.direction,m.intent,m.status,m.delivery_status,m.contact_id,"
                "COALESCE(m.sent_at,m.created_at) AS sent_at FROM messages m "
                "WHERE COALESCE(m.sent_at,m.created_at)>=?" + scope_sql,
                [since, *scope_args],
            ).fetchall()
        ]
        contact_rows = [
            dict(row) for row in c.execute(
                "SELECT id,segment,stage,last_message_at,created_at FROM dm_contacts"
                " WHERE COALESCE(account_deleted,0)=0" + contact_scope_sql,
                list(contact_scope_args),
            ).fetchall()
        ]

    inbound = [row for row in rows if row.get('direction') == 'inbound']
    outbound_sent = [
        row for row in rows
        if row.get('direction') == 'outbound'
        and str(row.get('delivery_status') or '') == 'sent'
    ]

    def _contact_ids(source: list[dict]) -> set[int]:
        result: set[int] = set()
        for row in source:
            value = row.get('contact_id')
            if value in (None, ''):
                continue
            try:
                result.add(int(value))
            except (TypeError, ValueError):
                continue
        return result

    # 所有阶段都以"窗口内有来信的客户"为起点，逐级收敛。
    received = _contact_ids(inbound)
    high_intent = _contact_ids([
        row for row in inbound if str(row.get('intent') or '') == 'high'
    ])
    replied = received & _contact_ids(outbound_sent)
    # 线索/成交必须落在同一个时间窗口里：否则"最近 30 天成交 3 单"会变成
    # "历史累计成交 50 单"，漏斗的时间维度形同虚设。
    window_contact_ids = _contacts_in_window(contact_rows, since)
    lead = {
        int(row['id']) for row in contact_rows
        if int(row['id']) in window_contact_ids
        and str(row.get('segment') or '') in ('qualified', 'contacted', 'converted')
    } & received
    converted = {
        int(row['id']) for row in contact_rows
        if int(row['id']) in window_contact_ids
        and str(row.get('segment') or '') == 'converted'
    } & lead

    stages = [
        {'stage': 'received', 'name': '收到私信', 'count': len(received)},
        {'stage': 'high_intent', 'name': '高意向', 'count': len(high_intent & received)},
        {'stage': 'replied', 'name': '已回复', 'count': len(replied)},
        {'stage': 'lead', 'name': '沉淀线索', 'count': len(lead)},
        {'stage': 'converted', 'name': '成交', 'count': len(converted)},
    ]
    # 逐级转化率（相对上一阶段）。
    for index, item in enumerate(stages):
        if index == 0:
            item['rate'] = 100.0 if item['count'] else 0.0
            continue
        previous = stages[index - 1]['count']
        item['rate'] = (
            round(item['count'] / previous * 100, 1) if previous else 0.0
        )
    return {
        'days': days,
        'stages': stages,
        # 消息条数与客户数不是一回事：阶段计数按客户算，这里额外给出消息量，
        # 免得运营把"客户数变少"误读成"没人找我们了"。
        'inbound_messages': len(inbound),
        'outbound_messages': len(outbound_sent),
    }


def completion_rate(days: int = 30) -> dict:
    """完播率/完读率。

    平台不直接给完播率，这里用"播放 / 发布条数"作为近似指标，
    并明确标注是估算值，不冒充平台的真实完播率。
    """
    days = max(1, min(int(days or 30), 365))
    since = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')
    accounts = access_scope.filter_accounts(_account_rows())
    with get_conn() as c:
        jobs = [
            dict(row) for row in c.execute(
                "SELECT type,status,created_at FROM jobs WHERE created_at>=?",
                (since,),
            ).fetchall()
        ]
        stats_rows = [
            dict(row) for row in c.execute(
                "SELECT platform,account,plays,published_at,fetched_at FROM content_stats "
                "WHERE content_key IS NOT NULL AND content_key!=''"
            ).fetchall()
        ]
    jobs = filter_current_account_jobs(jobs, accounts) if accounts else jobs
    stats_rows = filter_current_account_rows(stats_rows, accounts) if accounts else stats_rows
    published = sum(
        1 for job in jobs
        if str(job.get('status') or '') in ('success', 'partial_success')
    )
    plays = sum(int(row.get('plays') or 0) for row in stats_rows)
    contents = len(stats_rows)
    return {
        'days': days,
        'published': published,
        'contents': contents,
        'plays': plays,
        'avg_plays': round(plays / contents, 1) if contents else 0,
        # 估算的"每条内容播放完成度"指标：不是平台真实完播率。
        'estimated_completion': round(plays / published, 1) if published else 0,
        'estimated': True,
    }


STATS_SORT_FIELDS = {
    'contents', 'plays', 'avg_plays', 'likes', 'comments', 'collects',
    'followers', 'published_at',
}


def _optional_non_negative_int(value: Any, label: str) -> int | None:
    if value is None or str(value).strip() == '':
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{label}必须是整数') from exc
    if parsed < 0:
        raise ValueError(f'{label}不能小于 0')
    return parsed


def stats_summary(
    platform: int | str | None = None,
    account: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    min_plays: int | str | None = None,
    max_plays: int | str | None = None,
    sort_by: str = 'avg_plays',
    sort_order: str = 'desc',
) -> dict:
    """返回按平台、账号、发布时间和播放量筛选后的内容汇总。"""
    _db_prepare()
    platform_filter = _optional_non_negative_int(platform, '平台')
    if platform_filter == 0:
        raise ValueError('平台参数不正确')
    account_filter = str(account or '').strip() or None
    min_plays_filter = _optional_non_negative_int(min_plays, '最低播放量')
    max_plays_filter = _optional_non_negative_int(max_plays, '最高播放量')
    if (
        min_plays_filter is not None and max_plays_filter is not None
        and min_plays_filter > max_plays_filter
    ):
        raise ValueError('最低播放量不能大于最高播放量')

    start_value = str(start_date or '').strip() or None
    end_value = str(end_date or '').strip() or None
    start_at = _parse_time(start_value)
    end_at = _parse_time(end_value)
    if start_value and start_at is None:
        raise ValueError('开始日期格式不正确')
    if end_value and end_at is None:
        raise ValueError('结束日期格式不正确')
    if start_at and len(start_value) == 10:
        start_at = start_at.replace(hour=0, minute=0, second=0, microsecond=0)
    if end_at and len(end_value) == 10:
        end_at = end_at.replace(hour=23, minute=59, second=59, microsecond=999999)
    if start_at and end_at and start_at > end_at:
        raise ValueError('开始日期不能晚于结束日期')

    sort_field = str(sort_by or 'avg_plays').strip()
    if sort_field not in STATS_SORT_FIELDS:
        raise ValueError('排序字段不支持')
    sort_direction = str(sort_order or 'desc').strip().lower()
    if sort_direction not in {'asc', 'desc'}:
        raise ValueError('排序方向只支持 asc 或 desc')

    accounts = access_scope.filter_accounts(_account_rows())
    account_scope_key = tuple(sorted(
        (str(a.get('type') or ''), str(a.get('userName') or '')) for a in accounts
    ))
    cache_key = (
        account_scope_key, platform_filter, account_filter, start_value,
        end_value, min_plays_filter, max_plays_filter, sort_field,
        sort_direction,
    )
    _cached = _STATS_SUMMARY_CACHE.get(cache_key)
    if _cached and time.monotonic() - _cached[0] < _STATS_SUMMARY_CACHE_TTL:
        return _cached[1]

    with get_conn() as c:
        records = [dict(r) for r in c.execute(
            'SELECT * FROM publish_records ORDER BY id DESC LIMIT 500'
        ).fetchall()]
        # content_key 有唯一索引，每条内容只保留一行最新快照。
        rows = [dict(r) for r in c.execute('''
            SELECT * FROM content_stats
            WHERE content_key IS NOT NULL AND content_key != ''
            ORDER BY id DESC
        ''').fetchall()]

    records = filter_current_account_records(records, accounts)
    rows = filter_current_account_rows(rows, accounts)

    date_filter_active = start_at is not None or end_at is not None
    play_filter_active = (
        min_plays_filter is not None or max_plays_filter is not None
    )
    content_metric_filter_active = date_filter_active or play_filter_active
    filtered_rows = []
    undated_contents = 0
    for row in rows:
        platform_id = int(row.get('platform') or 0)
        row_account = str(row.get('account') or '').strip()
        if platform_filter is not None and platform_id != platform_filter:
            continue
        if account_filter is not None and row_account != account_filter:
            continue
        if date_filter_active:
            published_at = _parse_time(row.get('published_at'))
            if published_at is None:
                undated_contents += 1
                continue
            if start_at is not None and published_at < start_at:
                continue
            if end_at is not None and published_at > end_at:
                continue
        plays = int(row.get('plays') or 0)
        if min_plays_filter is not None and plays < min_plays_filter:
            continue
        if max_plays_filter is not None and plays > max_plays_filter:
            continue
        filtered_rows.append(row)
    rows = filtered_rows

    selected_account_names = {
        str(row.get('userName') or '').strip() for row in accounts
        if account_filter is None or str(row.get('userName') or '').strip() == account_filter
    }
    filtered_records = []
    for record in records:
        if platform_filter is not None and int(record.get('type') or 0) != platform_filter:
            continue
        if account_filter is not None:
            record_names = {
                str(item.get('userName') or '').strip()
                for item in _record_accounts(record, accounts)
            }
            if not (record_names & selected_account_names):
                continue
        filtered_records.append(record)
    records = filtered_records

    by_record: dict[int, list[dict]] = {}
    platform_totals: dict[int, dict] = {}
    account_totals: dict[tuple[int, str], dict] = {}
    # 话题按平台和账号拆分。即使选择“全部账号”，也不会把同名话题混成一行。
    topic_totals: dict[tuple[int, str, str], dict] = {}
    for row in rows:
        topics = set(_content_topics(row))
        row['topics'] = sorted(topics)
        if row.get('record_id'):
            by_record.setdefault(int(row['record_id']), []).append(row)
        platform_id = int(row.get('platform') or 0)
        p = platform_totals.setdefault(platform_id, {
            'platform': platform_id,
            'name': PLATFORM_NAMES.get(platform_id, str(platform_id)),
            'contents': 0, 'plays': 0, 'likes': 0, 'comments': 0,
            'collects': 0, 'shares': 0, 'followers': 0,
            'first_published_at': '', 'latest_published_at': '',
        })
        account_key = (platform_id, str(row.get('account') or '').strip())
        a = account_totals.setdefault(account_key, {
            'platform': account_key[0],
            'name': PLATFORM_NAMES.get(account_key[0], str(account_key[0])),
            'account': account_key[1], 'contents': 0, 'plays': 0,
            'likes': 0, 'comments': 0, 'collects': 0, 'shares': 0,
            'followers': 0, 'first_published_at': '',
            'latest_published_at': '',
        })
        row_published_at = _parse_time(row.get('published_at'))
        for target in (p, a):
            target['contents'] += 1
            for metric in (
                'plays', 'likes', 'comments', 'collects', 'shares', 'followers'
            ):
                target[metric] += int(row.get(metric) or 0)
            if row_published_at:
                first_at = _parse_time(target.get('first_published_at'))
                latest_at = _parse_time(target.get('latest_published_at'))
                if first_at is None or row_published_at < first_at:
                    target['first_published_at'] = row_published_at.strftime(
                        '%Y-%m-%d %H:%M:%S'
                    )
                if latest_at is None or row_published_at > latest_at:
                    target['latest_published_at'] = row_published_at.strftime(
                        '%Y-%m-%d %H:%M:%S'
                    )
        for topic in topics:
            topic_key = (platform_id, account_key[1], topic)
            t = topic_totals.setdefault(topic_key, {
                'platform': platform_id,
                'name': PLATFORM_NAMES.get(platform_id, str(platform_id)),
                'account': account_key[1], 'topic': topic,
                'contents': 0, 'plays': 0, 'likes': 0, 'comments': 0,
                'collects': 0, 'shares': 0, 'followers': 0,
                'first_published_at': '', 'latest_published_at': '',
            })
            t['contents'] += 1
            for metric in (
                'plays', 'likes', 'comments', 'collects', 'shares', 'followers'
            ):
                t[metric] += int(row.get(metric) or 0)
            if row_published_at:
                first_at = _parse_time(t.get('first_published_at'))
                latest_at = _parse_time(t.get('latest_published_at'))
                if first_at is None or row_published_at < first_at:
                    t['first_published_at'] = row_published_at.strftime(
                        '%Y-%m-%d %H:%M:%S'
                    )
                if latest_at is None or row_published_at > latest_at:
                    t['latest_published_at'] = row_published_at.strftime(
                        '%Y-%m-%d %H:%M:%S'
                    )

    for summary_row in list(platform_totals.values()) + list(account_totals.values()):
        summary_row['avg_plays'] = round(
            summary_row['plays'] / summary_row['contents'], 1
        ) if summary_row['contents'] else 0
    for topic_row in topic_totals.values():
        topic_row['avg_plays'] = round(
            topic_row['plays'] / topic_row['contents'], 1
        ) if topic_row['contents'] else 0

    kept_records = []
    for record in records:
        stats = by_record.get(int(record['id']), [])
        # 时间/播放量是内容指标，不能用一条无关的发布审计记录占位。
        if content_metric_filter_active and not stats:
            continue
        record['account_names'] = [
            str((account or {}).get('userName') or '')
            for account in _record_accounts(record, accounts)
            if (account or {}).get('userName')
        ]
        record['stats'] = stats
        record['stats_summary'] = {
            metric: sum(int(item.get(metric) or 0) for item in stats)
            for metric in (
                'plays', 'likes', 'comments', 'collects', 'shares', 'followers'
            )
        }
        record['content_count'] = len(stats)
        kept_records.append(record)
    records = kept_records

    def ordered(items, secondary: str):
        if sort_field == 'published_at':
            time_field = (
                'latest_published_at'
                if sort_direction == 'desc' else 'first_published_at'
            )
            dated = []
            undated = []
            for item in items:
                published_at = _parse_time(item.get(time_field))
                if published_at is None:
                    undated.append(item)
                else:
                    dated.append((published_at, item))
            dated.sort(
                key=lambda pair: (pair[0], str(pair[1].get(secondary) or '')),
                reverse=sort_direction == 'desc',
            )
            return [item for _published_at, item in dated] + undated
        return sorted(
            items,
            key=lambda item: (
                float(item.get(sort_field) or 0),
                float(item.get('plays') or 0),
                str(item.get(secondary) or ''),
            ),
            reverse=sort_direction == 'desc',
        )

    if sort_field == 'published_at':
        dated_contents = []
        undated_content_rows = []
        for row in rows:
            published_at = _parse_time(row.get('published_at'))
            if published_at is None:
                undated_content_rows.append(row)
            else:
                dated_contents.append((published_at, row))
        dated_contents.sort(
            key=lambda pair: (pair[0], int(pair[1].get('plays') or 0)),
            reverse=sort_direction == 'desc',
        )
        top_contents = [
            row for _published_at, row in dated_contents
        ] + undated_content_rows
    else:
        content_sort_field = (
            'plays' if sort_field in {'avg_plays', 'contents'} else sort_field
        )
        top_contents = sorted(
            rows,
            key=lambda row: (
                int(row.get(content_sort_field) or 0),
                int(row.get('plays') or 0),
                str(row.get('published_at') or ''),
            ),
            reverse=sort_direction == 'desc',
        )
    top_contents = top_contents[:200]
    _result = {
        'records': records,
        'platform_totals': ordered(platform_totals.values(), 'name'),
        'account_totals': ordered(account_totals.values(), 'account'),
        'topic_totals': ordered(topic_totals.values(), 'topic'),
        'top_contents': top_contents,
        'last_fetched_at': max(
            (r.get('fetched_at') for r in rows if r.get('fetched_at')),
            default=None,
        ),
        'sync': stats_status(),
        'filtered_contents': len(rows),
        'undated_contents': undated_contents,
        'filters': {
            'platform': platform_filter,
            'account': account_filter,
            'start_date': start_value,
            'end_date': end_value,
            'min_plays': min_plays_filter,
            'max_plays': max_plays_filter,
            'sort_by': sort_field,
            'sort_order': sort_direction,
        },
    }
    _STATS_SUMMARY_CACHE[cache_key] = (time.monotonic(), _result)
    return _result
