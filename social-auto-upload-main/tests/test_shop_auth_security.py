# -*- coding: utf-8 -*-
"""Security regressions for WeChat Channels shop authorization."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from uploader.tencent_uploader import shop_auth
from account_store import AccountStore
from uploader.tencent_uploader.shop_auth import (
    TencentShopAuthSession,
    shop_auth_path,
)


def test_shop_auth_uses_a_separate_logical_file(tmp_path: Path):
    account_file = tmp_path / "0123456789abcdef0123456789abcdef.json"
    resolved = shop_auth_path(account_file, tmp_path)
    assert resolved == tmp_path / "0123456789abcdef0123456789abcdef.shop-auth.json"
    assert resolved != account_file
    assert resolved.parent == tmp_path.resolve()


@pytest.mark.parametrize("bad_name", ["../../conf.py", "cookie.json", "abc.shop-auth.json"])
def test_shop_auth_rejects_paths_outside_the_account_credential_contract(
    tmp_path: Path, bad_name: str
):
    with pytest.raises(ValueError):
        shop_auth_path(tmp_path / bad_name, tmp_path)


def _fake_playwright():
    class Locator:
        async def inner_text(self, **_kwargs):
            return "授权成功"

    class Page:
        url = "https://channels.weixin.qq.com/shop"

        async def goto(self, *_args, **_kwargs):
            return None

        def locator(self, _selector):
            return Locator()

    class Context:
        async def new_page(self):
            return Page()

        async def storage_state(self, **_kwargs):
            raise AssertionError("shop auth must use the encrypted credential helper")

    class Browser:
        async def new_context(self):
            return Context()

        async def close(self):
            return None

    class Chromium:
        async def launch(self, **_kwargs):
            return Browser()

    class Manager:
        async def __aenter__(self):
            return SimpleNamespace(chromium=Chromium())

        async def __aexit__(self, *_args):
            return False

    return Manager()


def test_success_is_saved_through_the_encrypted_storage_helper(tmp_path: Path, monkeypatch):
    saved = []

    async def fake_save(context, path):
        saved.append((context, path))
        return True

    monkeypatch.setattr(shop_auth, "async_playwright", _fake_playwright)
    monkeypatch.setattr(shop_auth, "save_account_storage_state", fake_save)
    account_file = tmp_path / "0123456789abcdef0123456789abcdef.json"
    session = TencentShopAuthSession(
        account_file, credential_root=tmp_path, poll_interval=0, timeout_seconds=1,
    )

    result = asyncio.run(session.run())

    assert result["success"] is True
    assert result["credential"] == "0123456789abcdef0123456789abcdef.shop-auth.json"
    assert saved[0][1] == str(tmp_path / "0123456789abcdef0123456789abcdef.shop-auth.json")


def test_encrypted_save_failure_is_reported_instead_of_false_success(tmp_path: Path, monkeypatch):
    async def fake_save(_context, _path):
        return False

    monkeypatch.setattr(shop_auth, "async_playwright", _fake_playwright)
    monkeypatch.setattr(shop_auth, "save_account_storage_state", fake_save)
    account_file = tmp_path / "0123456789abcdef0123456789abcdef.json"
    session = TencentShopAuthSession(
        account_file, credential_root=tmp_path, poll_interval=0, timeout_seconds=1,
    )

    result = asyncio.run(session.run())

    assert result["success"] is False
    assert result["status"] == "credential_save_failed"


def test_account_deletion_removes_normal_and_shop_credentials(tmp_path: Path):
    store = AccountStore(tmp_path)
    cookie_dir = tmp_path / "cookiesFile"
    cookie_dir.mkdir(parents=True)
    stem = "0123456789abcdef0123456789abcdef"
    names = (
        f"{stem}.json", f"{stem}.enc",
        f"{stem}.shop-auth.json", f"{stem}.shop-auth.enc",
    )
    for name in names:
        (cookie_dir / name).write_text("{}", encoding="utf-8")

    assert {path.name for path in store.orphan_cookies()} == set(names)
    assert store.remove_credentials(f"{stem}.json") is True

    assert not any((cookie_dir / name).exists() for name in names)
