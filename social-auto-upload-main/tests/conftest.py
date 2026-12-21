# -*- coding: utf-8 -*-
"""让 ``import session_keeper`` 这类顶层导入在没有安装包的情况下也能跑。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def _isolated_publish_preflight(monkeypatch):
    """Keep legacy scheduler fixtures isolated from real credential files.

    ``publish_preflight`` itself documents this contract, but the environment
    switch was never applied.  Tests that exercise the gate call its functions
    directly; production still defaults to enabled.
    """
    monkeypatch.setenv("FLOWOPS_PUBLISH_PREFLIGHT", "0")
