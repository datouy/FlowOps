# -*- coding: utf-8 -*-
"""Stable platform capability catalog shared by REST clients and the web UI."""
from __future__ import annotations

from typing import Any

from account_store import PLATFORMS
from myUtils.platform_registry import PLATFORM_META, supports_api_publish


def build_catalog() -> list[dict[str, Any]]:
    catalog: list[dict[str, Any]] = []
    for platform_type in sorted(PLATFORM_META):
        meta = PLATFORM_META[platform_type]
        account_meta = PLATFORMS.get(platform_type, {})
        catalog.append({
            "type": platform_type,
            "key": str(account_meta.get("key") or f"platform-{platform_type}"),
            "label": str(meta.get("name") or account_meta.get("label") or "未知平台"),
            "supportsImageText": bool(meta.get("supports_image_text")),
            "supportsArticle": bool(meta.get("supports_article")),
            "supportsTimer": bool(meta.get("supports_timer")),
            "supportsDraft": bool(meta.get("supports_draft")),
            "supportsRemoteManage": bool(meta.get("supports_remote_manage")),
            "supportsApiPublish": supports_api_publish(platform_type),
            "verificationSupported": bool(meta.get("verification_supported")),
            "titleMaxLength": int(meta.get("title_max") or 30),
            "tagsMax": int(meta.get("tags_max") or 8),
            "descMaxLength": int(meta.get("desc_max") or 1000),
        })
    return catalog
