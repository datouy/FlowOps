# -*- coding: utf-8 -*-
"""选择器远端适配包（P0-4）：adapters/<platform>.yaml 有序候选 + 断言。

- 本地回退：adapters/*.yaml 不存在则用内置默认候选
- 远端签名拉取：FLOWOPS_ADAPTER_URL + FLOWOPS_ADAPTER_KEY，HMAC 校验后覆盖本地
- SelectorDrift：找不到时自动打包 URL/选择器/DOM/截图，一键导出
"""
from __future__ import annotations

import hashlib
import hmac as hmac_lib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

BASE = Path(__file__).resolve().parent
ADAPTER_DIR = BASE / "adapters"

BUILTIN = {
    "douyin": [
        # 2026-11 改版：会话行换成 data-e2e 钩子，旧版的 semi-list-item 已不存在。
        # 两个都放进来，改版回滚或灰度时都能命中。
        {"selector": "[data-e2e='conversation-item']", "assert": "visible", "timeout": 12000},
        {"selector": ".semi-list-item", "assert": "visible", "timeout": 8000},
        {"selector": "[class*='list-item']", "assert": "attached", "timeout": 8000},
        {"selector": "[class*='ConversationItem']", "assert": "attached", "timeout": 6000},
    ],
    "xiaohongshu": [
        {"selector": ".conversation-item", "assert": "visible", "timeout": 12000},
        {"selector": "[class*='conversation']", "assert": "attached", "timeout": 8000},
    ],
    "channels": [
        {"selector": "[class*='chat-item']", "assert": "visible", "timeout": 12000},
    ],
}


def _parse_simple_yaml(text: str) -> list[dict]:
    items: list[dict] = []
    cur: dict[str, Any] = {}
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("-"):
            if cur:
                items.append(cur)
            cur = {}
            rest = s[1:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                cur[k.strip()] = v.strip().strip('"').strip("'")
        elif ":" in s and cur is not None:
            k, v = s.split(":", 1)
            cur[k.strip()] = v.strip().strip('"').strip("'")
    if cur:
        items.append(cur)
    out = []
    for it in items:
        try:
            out.append({
                "selector": str(it.get("selector") or ""),
                "assert": str(it.get("assert") or "visible"),
                "timeout": int(str(it.get("timeout") or 8000)),
            })
        except ValueError:
            continue
    return [x for x in out if x["selector"]]


def candidates(platform: str) -> list[dict]:
    key = str(platform or "").strip().lower()
    path = ADAPTER_DIR / f"{key}.yaml"
    if path.is_file():
        try:
            parsed = _parse_simple_yaml(path.read_text(encoding="utf-8"))
            if parsed:
                return parsed
        except OSError:
            pass
    return list(BUILTIN.get(key, []))


def _atomic_write(path: Path, body: str, version: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp-{os.getpid()}")
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, path)
    if version:
        meta = path.with_suffix(path.suffix + ".meta.json")
        meta_tmp = meta.with_suffix(meta.suffix + f".tmp-{os.getpid()}")
        meta_tmp.write_text(json.dumps({
            "version": version,
            "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        }, ensure_ascii=False), encoding="utf-8")
        os.replace(meta_tmp, meta)


def adapter_versions() -> dict[str, str]:
    versions = {}
    for meta in ADAPTER_DIR.rglob("*.meta.json"):
        try:
            payload = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        key = (
            str(meta.relative_to(ADAPTER_DIR))
            .replace("\\", "/")
            .removesuffix(".yaml.meta.json")
        )
        versions[key] = str(payload.get("version") or "")
    return versions


def _remote_url_allowed(base: str) -> tuple[bool, str]:
    """远端适配源必须走 TLS；回环地址允许 http，方便本地联调。

    适配包是**数据**（选择器 + 断言），不是代码——这是本项目对
    "蚁小二远程 RPA 包在 vm 里跑"的回答：改版时能热更新，但没有任何
    执行能力。数据也必须防篡改，所以这里再补一道传输层约束：
    明文 HTTP 的适配包即便 HMAC 对得上，也可能被整体替换成"另一个
    合法签名"的旧包（重放到有漏洞的版本），TLS 是重放成本最低的防线。
    """
    from urllib.parse import urlparse

    parsed = urlparse(base)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https":
        return True, ""
    if parsed.scheme == "http" and host in {"127.0.0.1", "::1", "localhost"}:
        return True, ""
    return False, f"FLOWOPS_ADAPTER_URL 必须是 https（回环地址可用 http）：{parsed.scheme}://{host}"


def refresh_from_remote(timeout: float = 15.0) -> dict:
    """远端拉取适配包。

    选择器会在浏览器里执行，因此开启远端源后必须配置 HMAC 密钥，并携带
    ``X-FlowOps-Version``。文件先写临时文件再原子替换，避免进程中断留下半份 YAML。
    地址必须是 https（回环例外）——见 :func:`_remote_url_allowed`。
    """
    base = str(os.environ.get("FLOWOPS_ADAPTER_URL") or "").strip().rstrip("/")
    secret = str(os.environ.get("FLOWOPS_ADAPTER_KEY") or "")
    if not base:
        return {"updated": 0, "error": "未配置 FLOWOPS_ADAPTER_URL"}
    allowed, reason = _remote_url_allowed(base)
    if not allowed:
        return {"updated": 0, "error": reason}
    if not secret:
        return {"updated": 0, "error": "远端适配包必须配置 FLOWOPS_ADAPTER_KEY"}
    import urllib.request
    updated = 0
    errors: list[str] = []
    targets = [
        (f"adapters/{plat}.yaml", ADAPTER_DIR / f"{plat}.yaml", plat)
        for plat in ("douyin", "xiaohongshu", "channels")
    ]
    for platform, steps in PUBLISH_BUILTIN.items():
        for step in steps:
            targets.append((
                f"adapters/publish/{platform}.{step}.yaml",
                PUBLISH_DIR / f"{platform}.{step}.yaml",
                f"{platform}.{step}",
            ))
    for remote_path, target, key in targets:
        url = f"{base}/{remote_path}"
        try:
            req = urllib.request.Request(url, headers={"X-FlowOps-Platform": key})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "ignore")
                sig = resp.headers.get("X-FlowOps-Signature", "")
                version = str(resp.headers.get("X-FlowOps-Version") or "").strip()
            expect = hmac_lib.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()
            if not hmac_lib.compare_digest(expect, sig.removeprefix("sha256=")):
                errors.append(f"{key}: 签名校验失败")
                continue
            if not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z._-]{0,63}", version):
                errors.append(f"{key}: 缺少合法的 X-FlowOps-Version")
                continue
            if not _parse_simple_yaml(body):
                errors.append(f"{key}: 适配包为空或格式错误")
                continue
            _atomic_write(target, body, version)
            updated += 1
        except Exception as exc:
            errors.append(f"{key}: {str(exc)[:120]}")
    return {"updated": updated, "error": "；".join(errors), "versions": adapter_versions()}


def drift_pack(platform: str, url: str, tried: list[str], dom: str = "",
               screenshot: bytes | None = None) -> dict:
    """SelectorDrift 诊断包：URL/选择器/DOM/截图，打包为 JSON，一键导出。"""
    pack = {
        "platform": platform,
        "url": re.sub(r"([?&](?:token|access_token)=)[^&]+", r"\1***", url or ""),
        "tried": list(tried or []),
        "dom_len": len(dom or ""),
        "dom_head": (dom or "")[:20000],
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "has_screenshot": bool(screenshot),
    }
    if screenshot:
        pack["screenshot_bytes"] = len(screenshot)
    return pack


def save_drift_pack(pack: dict, screenshot: bytes | None = None) -> str:
    """一键导出：落盘到 logs/selector-drift-<platform>-<ts>.json，截图另存 png。"""
    outdir = BASE / "logs" / "selector-drift"
    try:
        outdir.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    ts = time.strftime("%Y%m%d-%H%M%S")
    plat = str(pack.get("platform") or "unknown")
    path = outdir / f"{plat}-{ts}.json"
    blob = dict(pack)
    if screenshot and not blob.get("has_screenshot"):
        blob["has_screenshot"] = True
        blob["screenshot_bytes"] = len(screenshot)
    shot_path = ""
    if screenshot:
        shot_path = str(outdir / f"{plat}-{ts}.png")
        try:
            with open(shot_path, "wb") as fh:
                fh.write(screenshot)
            blob["screenshot_path"] = shot_path
        except OSError:
            pass
    try:
        path.write_text(json.dumps(blob, ensure_ascii=False, indent=2)[:200000],
                        encoding="utf-8")
    except OSError:
        pass
    return str(path)


async def wait_first_visible_async(page, platform: str, default_timeout: int = 12000) -> dict:
    """按 adapters 有序候选依次 wait_for_selector，命中即返；全失败抛 SelectorDrift。"""
    from utils.errors import SelectorDriftError
    tried: list[str] = []
    for cand in candidates(platform):
        sel = str(cand.get("selector") or "")
        if not sel:
            continue
        tried.append(sel)
        try:
            await page.wait_for_selector(sel, timeout=int(cand.get("timeout") or default_timeout))
            return {"selector": sel, "assert": cand.get("assert")}
        except Exception:
            continue
    # 全失败：打包诊断信息，MTTR 从天降到 2 小时内
    url, dom = "", ""
    shot = None
    try:
        url = str(page.url or "")
    except Exception:
        pass
    try:
        dom = str(await page.content())[:60000]
    except Exception:
        pass
    try:
        shot = await page.screenshot(full_page=False)
    except Exception:
        shot = None
    pack = drift_pack(platform, url, tried, dom, shot)
    path = save_drift_pack(pack, shot)
    raise SelectorDriftError(f"选择器全部失效({platform})，诊断包已导出：{path}")


def wait_first_visible_sync(page, platform: str, default_timeout: int = 12000) -> dict:
    from utils.errors import SelectorDriftError
    tried: list[str] = []
    for cand in candidates(platform):
        sel = str(cand.get("selector") or "")
        if not sel:
            continue
        tried.append(sel)
        try:
            page.wait_for_selector(sel, timeout=int(cand.get("timeout") or default_timeout))
            return {"selector": sel, "assert": cand.get("assert")}
        except Exception:
            continue
    url, dom = "", ""
    shot = None
    try:
        url = str(page.url or "")
    except Exception:
        pass
    try:
        dom = str(page.content())[:60000]
    except Exception:
        pass
    try:
        shot = page.screenshot(full_page=False)
    except Exception:
        shot = None
    pack = drift_pack(platform, url, tried, dom, shot)
    path = save_drift_pack(pack, shot if isinstance(shot, (bytes, bytearray)) else None)
    raise SelectorDriftError(f"选择器全部失效({platform})，诊断包已导出：{path}")


# ---------------------------------------------------------------- 发布步骤
#
# 上面的 ``candidates`` 只覆盖**私信列表**。发布侧的选择器此前仍硬编码在
# uploader/*/main.py 里——平台改版一次，发布就得改代码发版。这里把发布流程
# 的**关键锚点**也外置成候选表：上传入口 / 发布按钮 / 登录态标志 / 成功标志。
# 这些是"改版最高发、失败最致命"的点；标题、话题这类有 text/placeholder 兜底
# 的，暂不纳入。

PUBLISH_DIR = ADAPTER_DIR / "publish"

PUBLISH_BUILTIN: dict[str, dict[str, list[dict]]] = {
    "tencent": {
        "upload_entry": [
            {"selector": 'input[type="file"]', "assert": "attached", "timeout": 15000},
            {"selector": 'button:has-text("发表视频")', "assert": "visible", "timeout": 15000},
        ],
        "publish_button": [
            {"selector": 'button.weui-desktop-btn:has-text("发表视频")', "assert": "visible", "timeout": 30000},
            {"selector": 'div.form-btns button:has-text("发表")', "assert": "visible", "timeout": 15000},
            {"selector": 'button:has-text("发表")', "assert": "visible", "timeout": 15000},
            {"selector": 'button:has-text("保存草稿")', "assert": "visible", "timeout": 15000},
        ],
        "login_marker": [
            {"selector": 'div:has-text("发表视频")', "assert": "visible"},
            {"selector": 'button:has-text("发表")', "assert": "visible"},
            {"selector": 'button:has-text("保存草稿")', "assert": "visible"},
        ],
        "qrcode_marker": [
            {"selector": "div.login-qrcode-wrap", "assert": "visible"},
            {"selector": "div.qrcode-wrap", "assert": "visible"},
            {"selector": "img.qrcode", "assert": "visible"},
            {"selector": 'span:has-text("微信扫码登录 视频号助手")', "assert": "visible"},
        ],
        "success_marker": [
            {"selector": ':has-text("发表成功")', "assert": "visible"},
            {"selector": ':has-text("发布成功")', "assert": "visible"},
            {"selector": ':has-text("已发表")', "assert": "visible"},
        ],
    },
    "baijiahao": {
        "publish_button": [
            {"selector": '[data-testid="publish-btn"]', "assert": "visible", "timeout": 15000},
            {"selector": 'button:text-is("发布")', "assert": "visible", "timeout": 15000},
            {"selector": 'button:has-text("发布")', "assert": "visible", "timeout": 15000},
        ],
    },
    "kuaishou": {
        "upload_entry": [
            {"selector": "button[class^='_upload-btn']", "assert": "visible", "timeout": 15000},
            {"selector": 'button:has-text("上传视频")', "assert": "visible", "timeout": 15000},
            {"selector": 'input[type="file"]', "assert": "attached", "timeout": 15000},
        ],
        "login_marker": [
            {"selector": "button[class^='_upload-btn']", "assert": "visible", "timeout": 10000},
            {"selector": 'button:has-text("上传视频")', "assert": "visible", "timeout": 10000},
        ],
        "qrcode_marker": [
            {"selector": 'img[src*="qrcode"]', "assert": "visible", "timeout": 10000},
            {"selector": 'p.qrcode-refresh', "assert": "visible", "timeout": 10000},
        ],
        "publish_confirm": [
            {"selector": "div.ant-modal-confirm-centered button.ant-btn-primary", "assert": "visible", "timeout": 8000},
        ],
        "success_marker": [
            {"selector": ':has-text("发布成功")', "assert": "visible", "timeout": 15000},
            {"selector": ':has-text("作品发布成功")', "assert": "visible", "timeout": 15000},
        ],
    },
    "weibo": {
        "video_entry": [
            {"selector": 'span:has-text("视频")', "assert": "visible", "timeout": 15000},
            {"selector": 'a:has-text("视频")', "assert": "visible", "timeout": 15000},
        ],
        "upload_entry": [
            {"selector": 'button:has-text("上传视频")', "assert": "visible", "timeout": 15000},
            {"selector": 'input[type="file"]', "assert": "attached", "timeout": 15000},
        ],
        "login_marker": [
            {"selector": '[class*="Nav_avatar"]', "assert": "visible", "timeout": 10000},
            {"selector": '[class*="woo-avatar"]', "assert": "visible", "timeout": 10000},
            {"selector": 'span:has-text("视频")', "assert": "visible", "timeout": 10000},
        ],
        "qrcode_marker": [
            {"selector": 'img[src*="qrcode"]', "assert": "visible", "timeout": 10000},
            {"selector": 'img[src*="qr"]', "assert": "visible", "timeout": 10000},
        ],
    },
    "douyin": {
        "upload_entry": [
            {"selector": "div[class^='container'] input[type='file']", "assert": "attached", "timeout": 15000},
            {"selector": "div[class^='container'] input.upload-input", "assert": "attached", "timeout": 15000},
            {"selector": 'div.progress-div [class^="upload-btn-input"]', "assert": "attached", "timeout": 15000},
            {"selector": 'input[type="file"]', "assert": "attached", "timeout": 15000},
        ],
        "publish_button": [
            {"selector": 'button:has-text("发布")', "assert": "visible", "timeout": 15000},
        ],
        "login_marker": [
            {"selector": 'div:has-text("发布视频")', "assert": "visible"},
            {"selector": 'button:has-text("发布")', "assert": "visible"},
        ],
        "qrcode_marker": [
            {"selector": ':has-text("扫码登录")', "assert": "visible"},
            {"selector": 'input[placeholder="请输入手机号"]', "assert": "visible"},
        ],
        "success_marker": [
            {"selector": ':has-text("发布成功")', "assert": "visible"},
            {"selector": ':has-text("已发布")', "assert": "visible"},
        ],
    },
    "xiaohongshu": {
        "upload_entry": [
            {"selector": "div[class^='upload-content'] input[class='upload-input']", "assert": "attached", "timeout": 15000},
            {"selector": "input.upload-input", "assert": "attached", "timeout": 15000},
            {"selector": 'input[type="file"][accept*="image"]', "assert": "attached", "timeout": 15000},
            {"selector": 'input[type="file"]', "assert": "attached", "timeout": 15000},
        ],
        "publish_button": [
            {"selector": 'button:has-text("发布")', "assert": "visible", "timeout": 15000},
            {"selector": 'button:has-text("定时发布")', "assert": "visible", "timeout": 15000},
        ],
        "login_marker": [
            {"selector": 'div:has-text("发布笔记")', "assert": "visible"},
            {"selector": 'button:has-text("发布")', "assert": "visible"},
        ],
        "qrcode_marker": [
            {"selector": 'div[class*="login-box"]', "assert": "visible"},
            {"selector": ':has-text("扫码登录")', "assert": "visible"},
            {"selector": ':has-text("手机号登录")', "assert": "visible"},
        ],
        "success_marker": [
            {"selector": ':has-text("发布成功")', "assert": "visible"},
        ],
    },
}


def publish_candidates(platform: str, step: str) -> list[dict]:
    """发布流程某一步骤的有序候选。远端 yaml 优先，内置兜底。"""
    key = str(platform or "").strip().lower()
    st = str(step or "").strip().lower()
    path = PUBLISH_DIR / f"{key}.{st}.yaml"
    if path.is_file():
        try:
            parsed = _parse_simple_yaml(path.read_text(encoding="utf-8"))
            if parsed:
                return parsed
        except OSError:
            pass
    return [dict(item) for item in PUBLISH_BUILTIN.get(key, {}).get(st, [])]


def _collect_drift(page, platform: str, tried: list[str]) -> str:
    """全失败时打包诊断信息，返回落盘路径。"""
    url, dom = "", ""
    shot = None
    try:
        url = str(page.url or "")
    except Exception:
        pass
    try:
        dom = str(page.content())[:60000]
    except Exception:
        pass
    try:
        shot = page.screenshot(full_page=False)
    except Exception:
        shot = None
    pack = drift_pack(platform, url, tried, dom, shot)
    return save_drift_pack(pack, shot if isinstance(shot, (bytes, bytearray)) else None)


async def wait_publish_step_async(page, platform: str, step: str,
                                 default_timeout: int = 15000) -> str:
    """等发布流程某一步骤的第一个候选出现，返回命中 selector；全失败抛 Drift。"""
    from utils.errors import SelectorDriftError
    tried: list[str] = []
    for cand in publish_candidates(platform, step):
        sel = str(cand.get("selector") or "")
        if not sel:
            continue
        tried.append(sel)
        try:
            await page.wait_for_selector(sel, timeout=int(cand.get("timeout") or default_timeout))
            return sel
        except Exception:
            continue
    path = await _async_collect_drift(page, platform, tried)
    raise SelectorDriftError(f"发布步骤 {step}({platform}) 选择器全部失效，诊断包已导出：{path}")


async def _async_collect_drift(page, platform: str, tried: list[str]) -> str:
    url, dom = "", ""
    shot = None
    try:
        url = str(page.url or "")
    except Exception:
        pass
    try:
        dom = str(await page.content())[:60000]
    except Exception:
        pass
    try:
        shot = await page.screenshot(full_page=False)
    except Exception:
        shot = None
    pack = drift_pack(platform, url, tried, dom, shot)
    return save_drift_pack(pack, shot if isinstance(shot, (bytes, bytearray)) else None)


async def publish_step_any_visible(page, platform: str, step: str) -> bool:
    """立即判断某一步骤的任一候选当前是否**存在且可见**（用于登录态判定）。"""
    for cand in publish_candidates(platform, step):
        sel = str(cand.get("selector") or "")
        if not sel:
            continue
        try:
            loc = page.locator(sel).first
            if await loc.count() and await loc.is_visible():
                return True
        except Exception:
            continue
    return False


def wait_publish_step_sync(page, platform: str, step: str,
                           default_timeout: int = 15000) -> str:
    from utils.errors import SelectorDriftError
    tried: list[str] = []
    for cand in publish_candidates(platform, step):
        sel = str(cand.get("selector") or "")
        if not sel:
            continue
        tried.append(sel)
        try:
            page.wait_for_selector(sel, timeout=int(cand.get("timeout") or default_timeout))
            return sel
        except Exception:
            continue
    path = _collect_drift(page, platform, tried)
    raise SelectorDriftError(f"发布步骤 {step}({platform}) 选择器全部失效，诊断包已导出：{path}")


def publish_step_any_visible_sync(page, platform: str, step: str) -> bool:
    for cand in publish_candidates(platform, step):
        sel = str(cand.get("selector") or "")
        if not sel:
            continue
        try:
            loc = page.locator(sel).first
            if loc.count() and loc.is_visible():
                return True
        except Exception:
            continue
    return False
