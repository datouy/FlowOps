# -*- coding: utf-8 -*-
"""验证：完全不登录（不带任何 cookie）时，各平台搜索页还能不能出数据。

用法：python _probe_nologin.py [关键词]

机制和 material_hub 完全一致（打开搜索页 + 拦截 XHR + 同一套解析器），
唯一区别是浏览器上下文是全新的、没有任何账号 storage_state。
"""
from __future__ import annotations

import sys

import material_hub as hub


def probe(platform: str, keyword: str, *, rounds: int = 4) -> dict:
    probe_cfg = hub.BROWSER_PROBES.get(platform)
    if not probe_cfg:
        return {"platform": platform, "error": "no browser probe"}

    from playwright.sync_api import sync_playwright

    collected: list[dict] = []
    seen: set[str] = set()
    title = ""

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-blink-features=AutomationControlled",
                "--lang=zh-CN",
                "--disable-dev-shm-usage",
            ],
        )
        context = browser.new_context(
            locale="zh-CN",
            timezone_id="Asia/Shanghai",
            viewport={"width": 1366, "height": 900},
            user_agent=hub._UA,
        )
        page = context.new_page()

        def on_response(resp) -> None:
            try:
                if not any(m in resp.url for m in probe_cfg["match"]):
                    return
                if resp.status != 200:
                    return
                payload = resp.json()
            except Exception:
                return
            for item in hub.PARSERS[platform](payload, keyword):
                if item["item_id"] in seen:
                    continue
                seen.add(item["item_id"])
                collected.append(item)

        page.on("response", on_response)
        target = hub._search_url(platform, keyword, None)
        try:
            page.goto(target, timeout=30000, wait_until="domcontentloaded")
            page.wait_for_timeout(4500)
            for _ in range(rounds):
                hub._scroll_once(page)
                page.wait_for_timeout(1800)
            title = page.title()
        except Exception as exc:
            title = f"<goto failed: {type(exc).__name__}: {exc}>"
        finally:
            try:
                context.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass

    return {
        "platform": platform,
        "title": title,
        "items": len(collected),
        "types": sorted({i["media_type"] for i in collected}),
        "sample": [i["title"][:24] for i in collected[:2]],
    }


def main() -> int:
    keyword = sys.argv[1] if len(sys.argv) > 1 else "漓江"
    print(f"未登录探测，关键词：{keyword}")
    for platform in ("douyin", "xiaohongshu", "kuaishou"):
        result = probe(platform, keyword)
        print(
            f"  [{platform}] items={result.get('items')} "
            f"types={result.get('types')} title={str(result.get('title'))[:40]}"
        )
        if result.get("sample"):
            print(f"            sample={result['sample']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
