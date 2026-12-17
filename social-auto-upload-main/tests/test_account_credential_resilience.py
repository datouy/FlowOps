from __future__ import annotations

from pathlib import Path

import pytest

import account_capabilities
import sau_backend
from account_store import file_identity, get_store
from utils.credential_crypto import write_storage_state


def _cookie_name(tag: str) -> str:
    return (tag * 32)[:32] + ".json"


def test_corrupt_credential_is_isolated_to_one_account(tmp_path: Path):
    store = get_store(tmp_path)
    cookies_dir = tmp_path / "cookiesFile"
    cookies_dir.mkdir(parents=True, exist_ok=True)

    good_name = _cookie_name("a")
    good_path = cookies_dir / good_name
    write_storage_state(
        good_path,
        {"cookies": [{"name": "sessionid", "value": "good-session"}], "origins": []},
    )
    good = store.upsert(3, cookie_name=good_name, name="正常账号", identity="good")

    bad_name = _cookie_name("b")
    bad_path = cookies_dir / bad_name.replace(".json", ".enc")
    bad_path.write_bytes(b"not-an-encrypted-credential")
    bad = store.upsert(3, cookie_name=bad_name, name="损坏账号", identity="bad")

    rows = store.list(3)

    assert {row["id"] for row in rows} == {good["id"], bad["id"]}
    by_id = {row["id"]: row for row in rows}
    assert by_id[good["id"]]["cookie"]["readable"] is True
    assert by_id[good["id"]]["status"] == 1
    assert by_id[bad["id"]]["cookie"]["readable"] is False
    assert by_id[bad["id"]]["status"] == 0
    assert by_id[bad["id"]]["statusText"] == "凭据异常"
    assert "重新登录" in by_id[bad["id"]]["failReason"]


def test_corrupt_credential_blocks_capabilities_but_keeps_record_visible():
    account = {
        "platform": {"type": 3},
        "status": 0,
        "failReason": "登录凭据无法读取，请重新登录该账号",
        "cookie": {
            "exists": True,
            "readable": False,
            "error": "登录凭据无法读取，请重新登录该账号",
        },
        "identity": {"bound": False},
        "automation": {"paused": False},
    }

    capabilities = account_capabilities.build_account_capabilities(account)

    assert capabilities["login"]["state"] == "blocked"
    assert capabilities["login"]["reason"] == "登录凭据无法读取，请重新登录该账号"
    assert capabilities["publish"]["state"] == "blocked"


def test_file_identity_does_not_raise_for_corrupt_credential(tmp_path: Path):
    bad = tmp_path / (_cookie_name("c").replace(".json", ".enc"))
    bad.write_bytes(b"broken")

    assert file_identity(bad, 3) == ("", "")


def test_accounts_api_returns_partial_list_for_corrupt_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    store = get_store(tmp_path)
    cookies_dir = tmp_path / "cookiesFile"
    cookies_dir.mkdir(parents=True, exist_ok=True)
    bad_name = _cookie_name("d")
    (cookies_dir / bad_name.replace(".json", ".enc")).write_bytes(b"broken")
    saved = store.upsert(3, cookie_name=bad_name, name="待重新登录", identity="bad-api")

    monkeypatch.setattr(sau_backend, "BASE_DIR", tmp_path)
    monkeypatch.setattr(sau_backend, "_apply_account_capabilities", lambda rows: rows)
    monkeypatch.setattr(sau_backend.runtime_config, "DEMO_MODE", False)

    response = sau_backend.app.test_client().get("/api/v2/accounts")

    assert response.status_code == 200
    payload = response.get_json()["data"]["accounts"]
    assert len(payload) == 1
    assert payload[0]["id"] == saved["id"]
    assert payload[0]["errorKind"] == "credential_undecryptable"
    assert payload[0]["cookie"]["readable"] is False
