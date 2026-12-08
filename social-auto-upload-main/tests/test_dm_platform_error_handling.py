# -*- coding: utf-8 -*-
"""Ensure one account failure is reported without masking the original error."""
from __future__ import annotations

from dm_platform_common import BaseDmSync, SyncError


def _adapter(scan):
    adapter = BaseDmSync.__new__(BaseDmSync)
    adapter._scan_accepts_quick = False
    adapter.error_types = (SyncError,)
    adapter.scan_account = scan
    adapter.friendly_error = lambda exc: f"friendly:{exc}"
    adapter._failed_account_result = lambda _account, message, transient=False: {
        "error": message,
        "transient": transient,
    }
    return adapter


def test_expected_sync_error_is_preserved():
    def fail(*_args, **_kwargs):
        raise SyncError("登录已失效")

    result = _adapter(fail)._scan_one({}, {"id": 1}, quick=False)

    assert result["error"] == "登录已失效"


def test_unexpected_sync_error_uses_the_friendly_message():
    def fail(*_args, **_kwargs):
        raise RuntimeError("raw dependency failure")

    result = _adapter(fail)._scan_one({}, {"id": 1}, quick=False)

    assert result["error"] == "friendly:raw dependency failure"
