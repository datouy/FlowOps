# -*- coding: utf-8 -*-
"""CLI and web account registry must resolve the same credential."""
from __future__ import annotations

from pathlib import Path

import sau_cli
from account_store import get_store
from utils.credential_crypto import write_storage_state


def _state():
    return {
        "cookies": [
            {
                "name": "sessionid",
                "value": "cli-web-shared-session",
                "domain": ".douyin.com",
                "path": "/",
                "expires": 4102444800,
            }
        ],
        "origins": [],
    }


def test_cli_prefers_the_web_registry_by_name_and_account_id(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sau_cli, "BASE_DIR", tmp_path)
    (tmp_path / "db").mkdir(parents=True)
    cookie_name = "0123456789abcdef0123456789abcdef.json"
    logical = tmp_path / "cookiesFile" / cookie_name
    write_storage_state(logical, _state())
    store = get_store(tmp_path)
    saved = store.upsert(
        3,
        cookie_name=cookie_name,
        name="Web Douyin",
        identity="web-account-1",
        identity_source="test",
    )

    assert sau_cli.resolve_account_file("douyin", "Web Douyin") == logical
    assert sau_cli.resolve_account_file("douyin", str(saved["id"])) == logical


def test_new_cli_login_uses_cookies_file_and_registers_the_account(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sau_cli, "BASE_DIR", tmp_path)
    (tmp_path / "db").mkdir(parents=True)
    logical = sau_cli.resolve_account_file("douyin", "New CLI Account")
    assert logical.parent == (tmp_path / "cookiesFile").resolve()
    assert len(logical.stem) == 32
    write_storage_state(logical, _state())

    result = sau_cli._register_cli_login(
        "douyin",
        "New CLI Account",
        {"success": True, "account_file": str(logical)},
    )

    assert result["accountId"] > 0
    accounts = get_store(tmp_path).list(3)
    assert len(accounts) == 1
    assert accounts[0]["name"] == "New CLI Account"
    assert accounts[0]["cookie"]["name"] == logical.name
    assert (tmp_path / "cookiesFile" / f"{logical.stem}.enc").is_file()


def test_bilibili_keeps_its_external_cli_credential_path(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sau_cli, "BASE_DIR", tmp_path)
    assert sau_cli.resolve_account_file("bilibili", "creator") == (
        tmp_path / "cookies" / "bilibili_creator.json"
    )
