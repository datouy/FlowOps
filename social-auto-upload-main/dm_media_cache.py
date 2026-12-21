# -*- coding: utf-8 -*-
"""Cache private-message media beside the local conversation database."""
from __future__ import annotations

import hashlib
import mimetypes
import re
from pathlib import Path
from urllib.parse import urlparse

import requests

from conf import BASE_DIR
from utils.account_http import account_headers, account_proxies, cookie_path_of
from utils.safe_outbound import validate_outbound_url

MAX_MESSAGE_MEDIA_BYTES = 80 * 1024 * 1024
NON_MEDIA_CONTENT_TYPES = {
    "application/json", "application/problem+json", "application/xml",
    "text/html", "text/plain",
}
IMAGE_MEDIA_SUFFIXES = {".avif", ".bmp", ".gif", ".jpeg", ".jpg", ".png", ".webp"}


def safe_media_stem(item: dict) -> str:
    raw = str(
        item.get("external_message_id") or item.get("media_url") or "media"
    )
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-.")[:100]
    if stem:
        return stem
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def cached_media(directory: str | Path, stem: str) -> tuple[Path, str] | None:
    """同一条消息的媒体已经落地时直接复用，不再联网重下。

    ``attach_message_media`` 每轮都会把窗口内的消息重新 attach 一遍，但以前
    没有任何磁盘检查：于是每轮都把这几十张图重新下一遍（实测 3 个会话
    29 个文件/轮，单轮被拖到几分钟）。文件按 ``external_message_id`` 命名，
    命中即复用。``stem-thumb.*``（视频封面）不会被 ``stem.*`` 误命中。
    """
    target_dir = Path(directory)
    if not target_dir.is_dir():
        return None
    prefix = f"{stem[:120]}."
    try:
        candidates = list(target_dir.iterdir())
    except OSError:
        return None
    for candidate in candidates:
        if not candidate.name.startswith(prefix) or not candidate.is_file():
            continue
        try:
            if candidate.stat().st_size <= 0:
                continue
        except OSError:
            continue
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        return candidate, content_type
    return None


def download_media(
    url: str,
    directory: str | Path,
    stem: str,
    *,
    referer: str = "",
    max_bytes: int = MAX_MESSAGE_MEDIA_BYTES,
    cookie_path: str | Path | None = None,
) -> tuple[Path, str]:
    """Download one bounded media file and return its local path and MIME type.

    ``cookie_path`` 指向账号的凭据文件：媒体下载必须用**该账号**的指纹 UA 和
    代理出口，否则同一个账号会在平台侧出现两种设备指纹和两个来源 IP。
    """
    url = str(url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("媒体地址格式不正确")
    # Validate the original host before requesting; redirects are rejected below
    # so an allowed CDN URL cannot bounce the downloader into an internal service.
    validate_outbound_url(url)
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    headers = account_headers(cookie_path, {
        "Accept": "image/avif,image/webp,image/*,video/*,*/*;q=0.8",
    })
    if referer:
        headers["Referer"] = referer
    proxies = account_proxies(cookie_path)
    try:
        response = requests.get(
            url, headers=headers, timeout=60, stream=True, proxies=proxies or None,
            allow_redirects=False,
        )
        if 300 <= int(response.status_code) < 400:
            response.close()
            raise RuntimeError("媒体地址返回重定向，已拒绝跨站跳转")
        response.raise_for_status()
    except requests.RequestException as exc:
        raise RuntimeError(f"下载媒体失败：{str(exc)[:200]}") from exc

    content_type = str(response.headers.get("Content-Type") or "").split(";", 1)[0].strip()
    content_type = content_type.lower()
    if content_type in NON_MEDIA_CONTENT_TYPES or content_type.startswith("text/"):
        response.close()
        raise RuntimeError(f"媒体地址返回了非媒体内容：{content_type or '未知类型'}")
    try:
        content_length = int(response.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        content_length = 0
    if content_length > max_bytes:
        response.close()
        raise RuntimeError(
            f"媒体文件超过 {max_bytes // (1024 * 1024)}MB，已停止下载"
        )
    suffix = mimetypes.guess_extension(content_type) or Path(parsed.path).suffix
    if suffix == ".jpe":
        suffix = ".jpg"
    if not suffix.startswith(".") or len(suffix) > 10:
        suffix = ".bin"
    target = target_dir / f"{stem[:120]}{suffix}"
    total = 0
    try:
        with target.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise RuntimeError(
                        f"媒体文件超过 {max_bytes // (1024 * 1024)}MB，已停止下载"
                    )
                handle.write(chunk)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    finally:
        response.close()
    if total <= 0:
        target.unlink(missing_ok=True)
        raise RuntimeError("媒体文件为空")
    return target, content_type


def attach_message_media(
    items: list[dict],
    account: dict,
    skipped: dict[str, int] | None = None,
    *,
    referer: str = "",
    cookie_path: str | Path | None = None,
    allow_download: bool = True,
    skip_media_types: tuple[str, ...] = ("video",),
) -> dict[str, int]:
    """Download message media and store portable paths relative to ``dm_media``.

    媒体下载复用账号的指纹 UA 与代理：``cookie_path`` 缺省时从 ``account``
    里取，保证直连通道与浏览器通道是同一个设备身份、同一个出口 IP。

    ``allow_download=False``：只记账不联网。快轮询每 30 秒一轮，若每轮都去下
    几十张图/视频，会白烧带宽并把整轮同步拖到几分钟（实测 3 个会话下 29 个文件）。
    ``skip_media_types``：默认跳过 ``video``。抖音视频私信一般只给封面，下原视频
    既慢又播不了，界面用占位文案即可。
    """
    skipped = skipped if skipped is not None else {}
    account_key = str(account.get("id") or account.get("userName") or "unknown")
    account_key = re.sub(r"[^A-Za-z0-9._-]+", "-", account_key)[:80] or "unknown"
    root = Path(BASE_DIR) / "dm_media"
    target_dir = root / account_key
    resolved_cookie = str(cookie_path or cookie_path_of(account) or "")
    skipped_types = {str(t) for t in (skip_media_types or ())}
    downloaded = 0
    failed = 0
    for item in items:
        media_type = str(item.get("media_type") or "")
        url = str(item.get("media_url") or "")
        thumb_url = str(item.get("media_thumb_url") or "")
        if not media_type or (not url and not thumb_url):
            continue
        stem = safe_media_stem(item)
        # 已经落过盘的图片先复用：这条命中既不联网也不占时间，
        # 顺手还能把库里丢掉的 media_path 补回来。
        # 视频不用缓存命中——视频卡片在库里只该是占位/封面，不能被当成
        # 可播放原片塞回去。
        if media_type != "video":
            cached = cached_media(target_dir, stem)
            if cached is not None:
                item["media_path"] = cached[0].relative_to(root).as_posix()
                skipped["媒体复用缓存"] = skipped.get("媒体复用缓存", 0) + 1
                continue
        # A video message can be skipped as an original file while still
        # carrying a useful poster image.  ``skip_media_types=('video',)`` is
        # specifically meant to avoid downloading large originals, not to
        # discard the only preview the user can see.  Let cover-only items
        # fall through to the thumbnail branch below.
        has_video_cover = (
            media_type == "video"
            and bool(thumb_url)
            and not item.get("media_thumb_path")
        )
        if media_type in skipped_types and not has_video_cover:
            skipped["媒体跳过(类型)"] = skipped.get("媒体跳过(类型)", 0) + 1
            continue
        if not allow_download:
            skipped["媒体跳过(未下载)"] = skipped.get("媒体跳过(未下载)", 0) + 1
            continue
        saved = False
        if url and media_type not in skipped_types:
            try:
                target, _content_type = download_media(
                    url, target_dir, stem, referer=referer,
                    cookie_path=resolved_cookie,
                )
                relative_path = target.relative_to(root).as_posix()
                # Douyin often exposes only a poster image for a video card.
                # Store that image as a cover so the UI does not try to play
                # a JPEG as a video element.
                if media_type == "video" and (
                    _content_type.startswith("image/")
                    or target.suffix.lower() in IMAGE_MEDIA_SUFFIXES
                ):
                    item["media_thumb_path"] = relative_path
                else:
                    item["media_path"] = relative_path
                saved = True
            except Exception:
                pass

        # 抖音视频私信通常只暴露封面，不提供原视频 URL。封面本身仍是
        # 有效媒体，应该在页面显示并支持预览，不能因为缺少原视频而丢弃。
        if media_type == "video" and thumb_url and thumb_url != url \
                and not item.get("media_thumb_path"):
            try:
                thumb, _content_type = download_media(
                    thumb_url, target_dir, stem + "-thumb", referer=referer,
                    max_bytes=8 * 1024 * 1024,
                    cookie_path=resolved_cookie,
                )
                item["media_thumb_path"] = thumb.relative_to(root).as_posix()
                saved = True
            except Exception:
                pass

        if saved:
            downloaded += 1
        else:
            failed += 1
            skipped["媒体下载失败"] = skipped.get("媒体下载失败", 0) + 1
    return {"downloaded": downloaded, "failed": failed}
