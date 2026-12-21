from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from utils.account_browser import (
    _ProfileGuard,
    account_fingerprint,
    open_persistent_account_context,
    persistent_account_context,
    save_account_storage_state,
)
from utils.account_environment import update_proxy
from utils.account_fingerprint import load_fingerprint
from utils import credential_crypto


class FakeContext:
    def __init__(self, options=None):
        self.options = dict(options or {})
        self.cookies_added = 0
        self.scripts_added = 0
        self.closed = False
        self.browser = None

    async def add_cookies(self, _cookies):
        self.cookies_added += 1

    async def add_init_script(self, script=None, **_kwargs):
        self.options.setdefault("init_scripts", []).append(script)
        self.scripts_added += 1

    async def close(self):
        self.closed = True


class FakeStorageContext:
    def __init__(self, state):
        self._state = state

    async def storage_state(self, **_kwargs):
        return self._state


class FakeChromium:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.launches: list[dict] = []
        self.contexts: list[FakeContext] = []

    async def launch(self, **kwargs):
        self.launches.append(dict(kwargs))

        chromium = self

        class Browser:
            def is_connected(self):
                return True

            async def new_context(self, **options):
                context = FakeContext(options)
                chromium.contexts.append(context)
                return context

        return Browser()

    async def launch_persistent_context(self, user_data_dir, **kwargs):
        context = FakeContext(kwargs)
        self.calls.append((user_data_dir, kwargs))
        self.contexts.append(context)
        return context


class FakePlaywright:
    def __init__(self):
        self.chromium = FakeChromium()


@pytest.fixture(autouse=True)
def _reset_shared_browser(monkeypatch):
    """Keep process-global browser caches isolated between tests."""
    from utils import browser_pool, shared_browser

    shared_browser.reset_for_tests()
    browser_pool.reset_for_tests()
    monkeypatch.setenv("FLOWOPS_SHARED_BROWSER", "1")
    yield
    shared_browser.reset_for_tests()
    browser_pool.reset_for_tests()


def _cookie(tmp_path, name="account.json", state=None):
    path = tmp_path / "cookiesFile" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state or {"cookies": [], "origins": []}), encoding="utf-8")
    return path


def test_save_account_storage_state_writes_encrypted_and_drops_plaintext(tmp_path, monkeypatch):
    monkeypatch.setenv(credential_crypto.MASTER_KEY_ENV, "unit-test-master-key")
    credential_crypto.reset_master_key_cache()
    cookie = tmp_path / "cookiesFile" / "account.json"
    cookie.parent.mkdir(parents=True, exist_ok=True)
    cookie.write_text(json.dumps({"cookies": [], "origins": []}), encoding="utf-8")
    state = {
        "cookies": [{
            "name": "sessionid", "value": "super-secret",
            "domain": ".douyin.com", "path": "/",
        }],
        "origins": [],
    }

    ok = asyncio.run(save_account_storage_state(FakeStorageContext(state), cookie))

    assert ok is True
    assert not cookie.exists()
    assert credential_crypto.secret_path(cookie).is_file()
    assert credential_crypto.read_storage_state(cookie) == state


def test_persistent_profile_is_stable_and_account_scoped(tmp_path, monkeypatch):
    # The shared-browser path intentionally uses storage_state contexts.  Keep
    # this focused regression in persistent mode, which is still used for
    # visible login windows and by the ``FLOWOPS_SHARED_BROWSER=0`` fallback.
    monkeypatch.setenv("FLOWOPS_SHARED_BROWSER", "0")
    first_cookie = _cookie(tmp_path, "first.json")
    second_cookie = _cookie(tmp_path, "second.json")

    async def scenario():
        playwright = FakePlaywright()
        async with persistent_account_context(
            playwright, first_cookie, account_id=11, headless=True,
        ):
            pass
        async with persistent_account_context(
            playwright, first_cookie, account_id=11, headless=True,
        ):
            pass
        async with persistent_account_context(
            playwright, second_cookie, account_id=12, headless=True,
        ):
            pass
        return playwright.chromium.calls

    calls = asyncio.run(scenario())
    assert calls[0][0] == calls[1][0]
    assert calls[0][0].endswith("auth-account-11")
    assert calls[2][0].endswith("auth-account-12")
    assert calls[0][0] != calls[2][0]


def test_fingerprint_stays_stable_and_proxy_is_launch_option(tmp_path):
    cookie = _cookie(tmp_path)
    first = account_fingerprint(cookie, account_id=7, seed="account-7")
    second = account_fingerprint(cookie, account_id=7, seed="different-seed-is-ignored")
    update_proxy(
        cookie,
        7,
        server="socks5://127.0.0.1:1080",
        username="operator",
        password="secret",
    )

    async def scenario():
        playwright = FakePlaywright()
        async with persistent_account_context(playwright, cookie, account_id=7):
            pass
        return playwright.chromium.contexts[0].options

    options = asyncio.run(scenario())
    assert first == second
    assert load_fingerprint(cookie) == first
    assert options["user_agent"] == first["user_agent"]
    assert options["proxy"] == {
        "server": "socks5://127.0.0.1:1080",
        "username": "operator",
        "password": "secret",
    }


def test_legacy_storage_state_is_hydrated_once(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWOPS_SHARED_BROWSER", "0")
    cookie = _cookie(tmp_path, state={
        "cookies": [{"name": "sid", "value": "x", "domain": ".example.com", "path": "/"}],
        "origins": [{
            "origin": "https://example.com",
            "localStorage": [{"name": "device", "value": "one"}],
        }],
    })

    async def scenario():
        playwright = FakePlaywright()
        async with persistent_account_context(playwright, cookie, account_id=4):
            pass
        async with persistent_account_context(playwright, cookie, account_id=4):
            pass
        return playwright.chromium.contexts

    contexts = asyncio.run(scenario())
    assert contexts[0].cookies_added == 1
    assert contexts[0].scripts_added == 2  # hydration script + fingerprint script
    assert contexts[1].cookies_added == 0
    assert contexts[1].scripts_added == 1


def test_account_fingerprint_cannot_be_overridden_by_context_kwargs(tmp_path):
    cookie = _cookie(tmp_path)

    async def scenario():
        playwright = FakePlaywright()
        context = await open_persistent_account_context(
            playwright,
            cookie,
            account_id=5,
            context_kwargs={
                "user_agent": "caller-override",
                "viewport": {"width": 800, "height": 600},
                "permissions": ["geolocation"],
            },
        )
        await context.close()
        return playwright.chromium.contexts[0].options

    options = asyncio.run(scenario())
    fingerprint = load_fingerprint(cookie)
    assert options["user_agent"] == fingerprint["user_agent"]
    assert options["viewport"] == fingerprint["viewport"]
    assert options["permissions"] == ["geolocation"]


def test_closing_handle_releases_profile_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWOPS_SHARED_BROWSER", "0")
    cookie = _cookie(tmp_path)

    async def scenario():
        playwright = FakePlaywright()
        first = await open_persistent_account_context(playwright, cookie, account_id=20)
        await first.close()
        async with persistent_account_context(playwright, cookie, account_id=20):
            pass

    asyncio.run(asyncio.wait_for(scenario(), timeout=2))


def test_profile_lock_is_shared_across_processes(tmp_path, monkeypatch):
    profile = tmp_path / "browser_profiles" / "auth-account-21"
    code = """
import sys
from pathlib import Path
from utils.account_browser import _ProfileGuard

guard = _ProfileGuard(Path(sys.argv[1]))
guard.acquire()
print("READY", flush=True)
sys.stdin.readline()
guard.release()
"""
    project_root = Path(__file__).resolve().parents[1]
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(profile)],
        cwd=project_root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == "READY"
        monkeypatch.setenv("FLOWOPS_PROFILE_LOCK_TIMEOUT_SECONDS", "0.3")
        with pytest.raises(RuntimeError, match="正被其他任务占用"):
            _ProfileGuard(profile).acquire()
        child.stdin.write("release\n")
        child.stdin.flush()
        assert child.wait(timeout=5) == 0
        with _ProfileGuard(profile):
            pass
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
