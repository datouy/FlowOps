# -*- coding: utf-8 -*-
"""Standalone publish executor process: owns all platform browser automation."""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import threading
import time

import conf_bootstrap  # noqa: F401

from loguru import logger

os.environ["FLOWOPS_PROCESS_ROLE"] = "executor"
os.environ.setdefault("FLOWOPS_BACKEND", "1")

import publish_jobs  # noqa: E402


def ensure_xvfb() -> subprocess.Popen | None:
    """Linux 无 DISPLAY 时自动拉起 Xvfb :99 并注入 DISPLAY。"""
    if os.name == "nt" or str(os.environ.get("DISPLAY") or "").strip():
        return None
    xvfb_bin = shutil.which("Xvfb")
    if not xvfb_bin:
        logger.warning("未找到 Xvfb 且未设置 DISPLAY，非 headless 浏览器动作可能失败")
        return None
    display = os.environ.get("FLOWOPS_XVFB_DISPLAY", ":99")
    proc = subprocess.Popen(
        [xvfb_bin, display, "-screen", "0", "1440x1000x24", "-nolisten", "tcp"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    os.environ["DISPLAY"] = display
    time.sleep(1.0)
    logger.info("Executor 已启动 Xvfb {}（PID={}）", display, proc.pid)
    return proc


def main() -> int:
    ensure_xvfb()
    stop = threading.Event()

    def _request_stop(*_args):
        stop.set()

    for signal_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        handler = getattr(signal, signal_name, None)
        if handler is None:
            continue
        try:
            signal.signal(handler, _request_stop)
        except (OSError, ValueError):
            continue

    import sau_backend
    sau_backend._start_background_tasks()

    logger.info(
        "FlowOps 独立执行器已启动：executor={} workers={}（含保活/私信/评论/同步/发布）",
        publish_jobs.EXECUTOR_ID, os.environ.get("FLOWOPS_PUBLISH_WORKERS", "2"),
    )
    try:
        while not stop.wait(1.0):
            publish_jobs.beat_executor()
    except KeyboardInterrupt:
        pass
    finally:
        publish_jobs.unregister_executor()
        logger.info("FlowOps 独立执行器已停止")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
