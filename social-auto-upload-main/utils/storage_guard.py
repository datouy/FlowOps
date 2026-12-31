# -*- coding: utf-8 -*-
"""本地媒体目录容量统计与可选配额。"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

from conf import BASE_DIR


def directory_size(path: str | Path) -> int:
    root = Path(path)
    if not root.exists():
        return 0
    total = 0
    for base, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += (Path(base) / name).stat().st_size
            except OSError:
                continue
    return total


def quota_bytes() -> int:
    try:
        gib = float(os.environ.get("FLOWOPS_MEDIA_QUOTA_GB", "0") or 0)
    except (TypeError, ValueError):
        gib = 0
    return max(0, int(gib * 1024 ** 3))


def media_usage(base_dir: str | Path | None = None) -> dict:
    base = Path(base_dir or BASE_DIR)
    parts = {
        "videoFile": directory_size(base / "videoFile"),
        "uploadFile": directory_size(base / "uploadFile"),
        "dmMedia": directory_size(base / "dm_media"),
    }
    total = sum(parts.values())
    quota = quota_bytes()
    return {
        "baseDir": str(base),
        "parts": parts,
        "usedBytes": total,
        "quotaBytes": quota,
        "remainingBytes": max(0, quota - total) if quota else None,
        "quotaPercent": round(total * 100 / quota, 1) if quota else None,
    }


def ensure_media_capacity(additional_bytes: int, base_dir: str | Path | None = None) -> None:
    """超出配置配额时抛 ``ValueError``；配额为 0 表示不限制。"""
    usage = media_usage(base_dir)
    quota = int(usage["quotaBytes"] or 0)
    if quota and int(usage["usedBytes"]) + max(0, int(additional_bytes or 0)) > quota:
        raise ValueError(
            "媒体目录已超过配额：已用 %.1f GB，配额 %.1f GB"
            % (usage["usedBytes"] / 1024 ** 3, quota / 1024 ** 3)
        )
    free = int(shutil.disk_usage(str(Path(base_dir or BASE_DIR))).free)
    if free - max(0, int(additional_bytes or 0)) < 256 * 1024 * 1024:
        raise ValueError("磁盘剩余空间不足 256MB，已拒绝写入")


def dm_media_cleanup(
    base_dir: str | Path | None = None,
    *,
    max_bytes: int | None = None,
    max_age_days: int | None = None,
) -> dict:
    """清理私信媒体缓存（LRU）：按最后访问/修改时间删除超龄与超配额文件。

    - max_age_days 默认读取 FLOWOPS_DM_MEDIA_MAX_AGE_DAYS（默认 90 天，0=不按天数清理）
    - max_bytes 默认读取 FLOWOPS_DM_MEDIA_QUOTA_GB（默认 5GB，0=不按容量清理）
    - outbound/ 本地发送副本不清理，避免影响仍在引用的发送记录
    不清理 messages 表数据库记录，只删缓存媒体文件，前端再次请求时可从平台重拉（若有远端 URL）。
    """
    import time

    base = Path(base_dir or BASE_DIR)
    root = base / "dm_media"
    if max_age_days is None:
        try:
            max_age_days = float(os.environ.get("FLOWOPS_DM_MEDIA_MAX_AGE_DAYS", "90") or 90)
        except ValueError:
            max_age_days = 90.0
    if max_bytes is None:
        try:
            gib = float(os.environ.get("FLOWOPS_DM_MEDIA_QUOTA_GB", "5") or 5)
        except ValueError:
            gib = 5.0
        max_bytes = max(0, int(gib * 1024 ** 3))

    if not root.is_dir():
        return {"removedFiles": 0, "freedBytes": 0, "remainingBytes": 0}

    now = time.time()
    candidates = []
    total_bytes = 0
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        try:
            if "outbound" in p.relative_to(root).parts:
                continue
            st = p.stat()
        except OSError:
            continue
        last_touch = max(float(st.st_atime or 0), float(st.st_mtime or 0))
        total_bytes += st.st_size
        candidates.append((last_touch, st.st_size, p))

    removed_files = 0
    freed_bytes = 0
    cutoff = now - max(0.0, float(max_age_days or 0)) * 86400 if max_age_days else None

    def _remove(entry):
        nonlocal removed_files, freed_bytes
        _ts, size, p = entry
        try:
            p.unlink()
            removed_files += 1
            freed_bytes += size
            return True
        except OSError:
            return False

    remaining = list(candidates)
    if cutoff is not None:
        keep = []
        for item in remaining:
            if item[0] < cutoff and _remove(item):
                total_bytes -= item[1]
            else:
                keep.append(item)
        remaining = keep

    if max_bytes and max_bytes > 0 and total_bytes > max_bytes:
        remaining.sort(key=lambda item: item[0])
        for item in remaining:
            if total_bytes <= max_bytes:
                break
            if _remove(item):
                total_bytes -= item[1]

    return {"removedFiles": removed_files, "freedBytes": freed_bytes, "remainingBytes": max(0, total_bytes)}


def storage_overview(base_dir: str | Path | None = None) -> dict:
    base = Path(base_dir or BASE_DIR)
    usage = media_usage(base)
    db_files = {}
    for path in (base / "db").glob("*.db"):
        try:
            db_files[path.name] = path.stat().st_size
        except OSError:
            continue
    disk = shutil.disk_usage(str(base))
    usage["databases"] = db_files
    usage["databaseBytes"] = sum(db_files.values())
    usage["diskFreeBytes"] = int(disk.free)
    usage["diskTotalBytes"] = int(disk.total)
    return usage
