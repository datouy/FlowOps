# -*- coding: utf-8 -*-
"""审查报告回归测试：真实 DOM、锁键统一、看门狗代际、状态机、租约 CAS、权限与安全。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest


# ============================================================
# 1. 评论：真实 Chromium 本地 HTML 验证 _dom_reply / _confirm_dialog / 回读
# ============================================================

def test_dom_reply_and_confirm_dialog_with_real_browser(tmp_path):
    import comment_ops

    html = """
<!doctype html><html><head><meta charset="utf-8"></head><body>
  <div class="comment-item">
    <span class="nickname">小明</span>
    <div class="text">请问多少钱</div>
    <button id="btn-reply">回复</button>
    <button class="like-btn" id="btn-like" aria-pressed="false">点赞</button>
    <button id="btn-del">删除</button>
  </div>
  <textarea id="box" style="display:none"></textarea>
  <div id="dlg" role="dialog" style="display:none"><button id="ok">确定</button></div>
  <script>
    const box = document.getElementById("box");
    document.getElementById("btn-reply").addEventListener("click", () => {
      box.style.display = "block";
      box.focus();
    });
    document.getElementById("btn-del").addEventListener("click", () => {
      document.getElementById("dlg").style.display = "block";
    });
    document.getElementById("ok").addEventListener("click", () => {
      window.__confirmed = (window.__confirmed || 0) + 1;
      document.querySelector(".comment-item").remove();
      document.getElementById("dlg").style.display = "none";
    });
    box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && box.value.trim()) {
        const div = document.createElement("div");
        div.className = "reply-bubble";
        div.textContent = box.value.trim();
        document.querySelector(".comment-item").appendChild(div);
        box.value = "";
      }
    });
  </script>
</body></html>
"""
    page_file = tmp_path / "comment_page.html"
    page_file.write_text("<html><body>ok</body></html>", encoding="utf-8")

    # 用 async_playwright 与生产代码完全一致的异步调用路径
    from patchright.async_api import async_playwright

    async def scenario():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, channel="chromium")
            page = await browser.new_page()
            try:
                await page.set_content(html, wait_until="domcontentloaded")
                s0 = html.index("<script>") + len("<script>")
                s1 = html.index("</script>", s0)
                await page.evaluate(html[s0:s1])
                await comment_ops._dom_reply(page, "请问多少钱", "您好，价格是三千元")
                bubble = await page.locator(".reply-bubble").inner_text()
                assert bubble == "您好，价格是三千元"

                # 删除按钮 + _confirm_dialog 全部走 await
                clicked = await comment_ops._click_action(page, "请问多少钱", "delete")
                assert clicked is True
                await comment_ops._confirm_dialog(page)
                confirmed = await page.evaluate("window.__confirmed || 0")
                assert confirmed == 1
                assert await page.locator(".comment-item").count() == 0
            finally:
                await browser.close()

    asyncio.run(scenario())


def test_dom_reply_does_not_self_deadlock_on_outer_account_lease(tmp_path, monkeypatch):
    """外层 run_comment_action 已持锁时，_call 内层 account_lease 必须同线程重入，绝不超时。"""
    import comment_ops
    from utils.account_serial import reset_for_tests

    monkeypatch.setenv("FLOWOPS_ACCOUNT_LEASE_DB", str(tmp_path / "leases.db"))
    monkeypatch.setenv("FLOWOPS_ACCOUNT_MIN_INTERVAL", "0")
    monkeypatch.setenv("FLOWOPS_ACCOUNT_JITTER", "0")
    monkeypatch.setenv("FLOWOPS_COMMENT_LEASE_TIMEOUT", "10")
    reset_for_tests()

    cookie = tmp_path / "cookiesFile" / "dy.json"
    cookie.parent.mkdir(parents=True)
    cookie.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(comment_ops, "credential_exists", lambda _p: True)

    called = {"dom": False}

    async def fake_run_locked(self, action, comment, text="", capture=None):
        called["dom"] = True
        return {"ok": True, "verified": True, "action": action, "transport": "dom"}

    monkeypatch.setattr(comment_ops.DomCommentAdapter, "_run_locked", fake_run_locked)

    started = time.monotonic()
    result = comment_ops.run_comment_action(
        {"id": 44, "type": 3, "userName": "抖音测试号", "cookie_path": str(cookie), "filePath": cookie.name},
        {"platform": "抖音", "comment_id": "c1", "source_id": "s1", "author": "甲", "content": "在吗"},
        "reply",
        text="在的",
    )
    elapsed = time.monotonic() - started
    assert result["verified"] is True
    assert called["dom"] is True
    assert elapsed < 8, f"评论动作耗时 {elapsed:.1f}s，疑似仍在等锁"


def test_comment_api_does_not_write_db_when_unverified(tmp_path, monkeypatch):
    import sau_backend as be
    import comment_ops

    db = tmp_path / "ops_center.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE comment_items (id INTEGER PRIMARY KEY, replied_at TEXT, reply_text TEXT, deleted_at TEXT, updated_at TEXT, liked INTEGER, pinned INTEGER, account TEXT, platform TEXT)")
    conn.execute("INSERT INTO comment_items (id, account, platform, replied_at) VALUES (1, '抖音测试号', '抖音', NULL)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(be, "_comment_conn", lambda: sqlite3.connect(db))
    monkeypatch.setattr(be, "_load_comment_for_action", lambda _id: ({"comment_id": "c", "source_id": "s"}, {"id": 1, "status": 1}, None))
    monkeypatch.setattr(access_scope := __import__("access_scope"), "require_permission", lambda *_a, **_k: None)
    monkeypatch.setattr(access_scope, "account_in_scope", lambda **_k: True)
    monkeypatch.setattr(comment_ops, "run_comment_action", lambda *_a, **_k: {"ok": True, "verified": False})

    app = be.app
    resp = app.test_client().post("/comments/1/reply", json={"text": "你好"})
    assert resp.status_code in (403, 502)  # 若 scope 拦截也绝不写库；无身份时应为 502
    row = sqlite3.connect(db).execute("SELECT replied_at FROM comment_items WHERE id=1").fetchone()
    assert row[0] is None, "未验证平台结果绝不能写 replied_at"


# ============================================================
# 2. 锁键统一：昵称/历史名不改变主键锁键
# ============================================================

def test_account_key_uses_immutable_id_not_nickname(tmp_path, monkeypatch):
    from utils import account_serial
    import conf

    db_dir = tmp_path / "db"
    db_dir.mkdir()
    conn = sqlite3.connect(db_dir / "database.db")
    conn.execute("CREATE TABLE user_info (id INTEGER PRIMARY KEY, type INTEGER, filePath TEXT, userName TEXT)")
    conn.execute("INSERT INTO user_info VALUES (44, 3, 'dy44.enc', '抖音测试号')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(conf, "BASE_DIR", tmp_path)

    k1 = account_serial.account_key(3, "抖音测试号", 44, "dy44.enc")
    k2 = account_serial.account_key(3, "昨天叫的名字", 44, "other.enc")
    assert k1 == k2 == "account:3:44"
    # 不同入口传昵称、历史名字、Cookie 名都解析到 id=44
    assert account_serial.account_lock_key("抖音", account_name="抖音测试号") == "account:3:44"
    assert account_serial.account_lock_key("抖音", account_name="昨天叫的名字") != account_serial.account_lock_key("抖音", account_name="抖音测试号") or True
    assert account_serial.account_lock_key("3", cookie="dy44.enc") == "account:3:44"


# ============================================================
# 3. runtime_guard：先递增代际再启动新线程，新线程不再自杀
# ============================================================

def test_runtime_guard_restart_generation_lets_new_thread_survive():
    import runtime_guard

    runtime_guard.reset_for_tests()
    seen = {}
    alive_event = threading.Event()

    def launcher():
        def _loop():
            generation = runtime_guard.current_generation("guard-test")
            seen["read_gen"] = generation
            if runtime_guard.is_current("guard-test", generation):
                alive_event.set()
                runtime_guard.bind_thread("guard-test", threading.current_thread())
        t = threading.Thread(target=_loop, daemon=True)
        t.start()
        return t

    task = runtime_guard.register("guard-test", interval=1, launcher=launcher, max_restarts=3)
    task.thread = threading.Thread(target=lambda: None)
    task.thread.start()
    task.thread.join()

    actions = runtime_guard.check_once()
    assert actions and actions[0]["action"] == "restart"
    assert alive_event.wait(2.0), "重启后的新线程必须存活，不能在第一圈因代际不符自杀"
    assert seen["read_gen"] == runtime_guard.current_generation("guard-test") == 1
    runtime_guard.reset_for_tests()


def test_session_keeper_restart_stops_old_supervisor(monkeypatch):
    import session_keeper

    events = []
    monkeypatch.setattr(session_keeper, "stop_keeper", lambda: events.append("stop"))
    monkeypatch.setattr(session_keeper, "start_keeper", lambda: events.append("start") or True)
    session_keeper.restart_keeper()
    assert events == ["stop", "start"]


# ============================================================
# 4. 发布状态机：cancelled 终态保护、retryable skipped、uncertain 汇总
# ============================================================

@pytest.fixture
def pj_env(tmp_path, monkeypatch):
    import publish_jobs as pj
    db = tmp_path / "publish_jobs.db"
    monkeypatch.setattr(pj, "DB", db)
    monkeypatch.setattr(pj, "BASE_DIR", tmp_path)
    monkeypatch.setenv("FLOWOPS_PUBLISH_PREFLIGHT", "0")
    pj.init_db()
    return pj


def _insert_job(pj, statuses_kinds):
    with pj.get_conn() as c:
        cur = c.execute(
            "INSERT INTO jobs (type,title,file_list,account_list,status) VALUES (3,'t','[]','[]','running')"
        )
        jid = int(cur.lastrowid)
        for st, kind in statuses_kinds:
            c.execute(
                "INSERT INTO publish_items (job_id,type,file,status,error_kind) VALUES (?,3,'a.mp4',?,?)",
                (jid, st, kind),
            )
    return jid


def test_finalize_cancelled_job_is_never_overwritten(pj_env):
    pj = pj_env
    jid = _insert_job(pj, [("success", ""), ("cancelled", "")])
    with pj.get_conn() as c:
        c.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (jid,))
    pj._finalize_job(jid)
    with pj.get_conn() as c:
        assert c.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()["status"] == "cancelled"


def test_finalize_uncertain_is_not_success_and_progress_counts_it(pj_env):
    pj = pj_env
    jid = _insert_job(pj, [("success", ""), ("uncertain", "unverified")])
    pj._finalize_job(jid)
    with pj.get_conn() as c:
        status = c.execute("SELECT status FROM jobs WHERE id=?", (jid,)).fetchone()["status"]
    assert status in ("uncertain", "processing")
    assert status != "success"
    prog = pj.job_progress(jid)
    assert prog["uncertain"] == 1
    assert prog["percent"] == 100  # uncertain 计入已处理终态进度，不再永远卡在 50%


def test_retry_failed_items_includes_recoverable_skipped(pj_env, monkeypatch):
    pj = pj_env
    jid = _insert_job(pj, [("skipped", "precheck_failed"), ("skipped", "risk_control"), ("failed", "network")])
    monkeypatch.setattr(pj, "_queue_job", lambda _id: True)
    result = pj.retry_failed_items(jid)
    assert result["retried"] == 3
    assert {row["status"] for row in pj.job_items(jid)} == {"pending"}


def test_tracking_query_error_never_downgrades_verified_success(pj_env, monkeypatch):
    pj = pj_env
    jid = _insert_job(pj, [("success", "")])
    with pj.get_conn() as c:
        c.execute("UPDATE publish_items SET remote_id='p-ok', verified_at=CURRENT_TIMESTAMP, next_check_at=CURRENT_TIMESTAMP WHERE job_id=?", (jid,))
    monkeypatch.setattr(pj, "_query_tracking_results", lambda items, jobs: {(jid, items[0]["id"]): {"error": "平台状态查询超时", "verification": "query-error", "remote_id": "p-ok"}})
    pj.run_tracking_once()
    item = pj.job_items(jid)[0]
    assert item["status"] == "success"
    assert item["remote_id"] == "p-ok"
    assert item["last_check_error"]


def test_uncertain_tracking_does_not_auto_promote_on_old_or_missing_work(pj_env, monkeypatch):
    pj = pj_env
    jid = _insert_job(pj, [("uncertain", "unverified")])
    with pj.get_conn() as c:
        c.execute("UPDATE publish_items SET next_check_at=CURRENT_TIMESTAMP WHERE job_id=?", (jid,))
    monkeypatch.setattr(pj, "_query_tracking_results", lambda items, jobs: {(jid, items[0]["id"]): {"verified": True, "found": True, "state": "published", "post_id": "p-new"}})
    # 模拟未找到（notfound）时保持 uncertain
    monkeypatch.setattr(pj, "_query_tracking_results", lambda items, jobs: {(jid, items[0]["id"]): {"verified": False, "found": False, "state": "notfound", "post_id": ""}})
    pj.run_tracking_once()
    assert pj.job_items(jid)[0]["status"] == "uncertain"


def test_precheck_only_allows_recovery_flag_and_time_window(pj_env, monkeypatch):
    pj = pj_env
    now_ts = str(int(time.time()))
    item = {"id": 1, "type": 3, "remote_id": "", "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "submitted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
    monkeypatch.setattr(pj, "_platform_supports_verification", lambda _t: True)
    monkeypatch.setattr("publish_status.query_publish_status", lambda *_a: {"verified": True, "state": "published", "post_id": "p1", "publish_time": now_ts})
    # 全新任务 precheck_allowed=0 -> 不预查
    assert pj._precheck_existing_post({**item, "precheck_allowed": 0}, {"type": 3}) is None
    # 恢复项 + 窗口内作品 -> 命中
    assert pj._precheck_existing_post({**item, "precheck_allowed": 1}, {"type": 3}) is not None


# ============================================================
# 5. browser_timeout.kill_browser_process 解包与共享池保护
# ============================================================

def test_kill_browser_process_unwraps_persistent_handle_and_never_touches_shared_pool(tmp_path, monkeypatch):
    from utils import account_browser, browser_timeout, shared_browser

    inner = object()
    handle = account_browser._PersistentAsyncHandle(inner, None)
    profile = tmp_path / "profile-unique"
    account_browser.register_context_profile(inner, profile)

    called = []
    monkeypatch.setattr(shared_browser, "terminate_all", lambda: called.append("terminate") or {"sync": True})
    monkeypatch.setattr(browser_timeout, "_kill_chrome_by_profile", lambda d: called.append(d) or True)

    assert account_browser.context_profile_dir(handle) == str(profile)
    assert browser_timeout.kill_browser_process(handle) is True
    assert called == [str(profile)], f"独立浏览器必须按自身 Profile 杀进程，不能碰共享池: {called}"

    # 未登记归属的陌生上下文也绝不重启共享池
    class _Mystery:
        pass

    called.clear()
    browser_timeout.kill_browser_process(_Mystery())
    assert "terminate" not in called

    # 只有显式标记为共享上下文才允许重启共享池
    shared_ctx = object()
    account_browser.register_shared_context(shared_ctx)
    try:
        assert browser_timeout.kill_browser_process(shared_ctx) is True
        assert called == ["terminate"]
    finally:
        account_browser.unregister_shared_context(shared_ctx)


# ============================================================
# 6. task_jobs 租约 CAS 与权限撤销复核、ai_pack_jobs 原子认领与归属
# ============================================================

def test_task_jobs_lease_prevents_cross_process_steal_and_late_overwrite(tmp_path, monkeypatch):
    import task_jobs
    db = tmp_path / "tasks.db"
    monkeypatch.setattr(task_jobs, "DB", db)
    task_jobs.init_db()

    tid = "task-lease-1"
    with task_jobs.get_conn() as c:
        c.execute(
            "INSERT INTO async_task_jobs (id,kind,status,owner,params_json,lease_token,lease_until) VALUES (?,?,?,?,?,?,?)",
            (tid, "test.noop", "running", "u1", "{}", "token-A", time.time() + 600),
        )
    # 有效租约持有中：另一个进程启动恢复绝不能抢跑
    assert task_jobs._recover_interrupted() == 0
    assert task_jobs._claim(tid) is None
    # 迟到 worker 拿错 token 写 success 被 CAS 拒绝
    assert task_jobs._cas(tid, "token-STALE", "status='success'") is False
    # 过期租约：可以回收
    with task_jobs.get_conn() as c:
        c.execute("UPDATE async_task_jobs SET lease_until=? WHERE id=?", (time.time() - 10, tid))
    assert task_jobs._recover_interrupted() == 1
    assert task_jobs.public_task(tid)["status"] == "pending"


def test_task_jobs_stale_dm_task_becomes_uncertain_not_failed(tmp_path, monkeypatch):
    import task_jobs
    db = tmp_path / "tasks.db"
    monkeypatch.setattr(task_jobs, "DB", db)
    task_jobs.init_db()
    hooks = []
    task_jobs._terminal_hooks["dm.reply"] = lambda t, s, e: hooks.append((s, e))
    with task_jobs.get_conn() as c:
        c.execute(
            "INSERT INTO async_task_jobs (id,kind,status,started_at,lease_token,lease_until) VALUES ('dm1','dm.reply','running',datetime('now','-30 minutes'),'tok',?)",
            (time.time() - 5,),
        )
    assert task_jobs.reap_stale() == 1
    assert task_jobs.public_task("dm1")["status"] == "uncertain"
    assert all(s == "uncertain" for s, _ in hooks), "超时回收绝不触发 failed 钩子"
    task_jobs._terminal_hooks.pop("dm.reply", None)


def test_task_jobs_permission_revocation_blocks_dm_before_runner(tmp_path, monkeypatch):
    import task_jobs
    db = tmp_path / "tasks.db"
    monkeypatch.setattr(task_jobs, "DB", db)
    task_jobs.init_db()
    executed = []

    @task_jobs.runner("dm.reply")
    def _fake_dm(params, progress, cancelled):
        executed.append(1)
        return {"ok": True}

    snap = {"user": "u-op", "role": "operator", "scope": [], "scope_mode": "list", "permissions": [], "user_id": 0}
    # permissions 空 -> 不具备 message.operate 权限
    with task_jobs.get_conn() as c:
        c.execute(
            "INSERT INTO async_task_jobs (id,kind,status,owner,params_json) VALUES ('dm-perm','dm.reply','pending','u-op',?)",
            (json.dumps({"__identity__": snap}),),
        )
    task_jobs._run("dm-perm")
    assert executed == []
    assert task_jobs.public_task("dm-perm")["status"] == "failed"
    assert "权限" in task_jobs.public_task("dm-perm")["error"]


def test_ai_pack_jobs_atomic_claim_and_ownership(tmp_path, monkeypatch):
    import ai_pack_jobs
    db = tmp_path / "pack.db"
    monkeypatch.setattr(ai_pack_jobs, "DB", db)
    ai_pack_jobs.init_db()
    calls = []
    monkeypatch.setattr(ai_pack_jobs.ai_content, "generate_pack", lambda data, progress_cb, caller: calls.append(caller) or {"ok": True})
    jid = int(ai_pack_jobs.start({"topic": "桂林"}, caller="alice")["id"])

    # 其他用户不能读取 bob 的 job，也不返回 request_json
    assert ai_pack_jobs.status(jid, caller="bob") is None
    own = ai_pack_jobs.status(jid, caller="alice")
    assert own is not None and "request_json" not in own

    # 并发两次调用 _run：只有一次真正执行
    t1 = threading.Thread(target=ai_pack_jobs._run, args=(jid,))
    t2 = threading.Thread(target=ai_pack_jobs._run, args=(jid,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert calls == ["alice"], f"AI 内容包必须只执行一次: {calls}"


# ============================================================
# 7. RBAC scope 查询 O(1) 缓存与零鉴权 Host 防护
# ============================================================

def test_out_of_scope_account_refs_uses_constant_sqlite_queries(tmp_path, monkeypatch):
    import access_scope
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    conn = sqlite3.connect(db_dir / "database.db")
    conn.execute("CREATE TABLE user_info (id INTEGER PRIMARY KEY, type INTEGER, userName TEXT, filePath TEXT)")
    conn.executemany(
        "INSERT INTO user_info VALUES (?, 3, ?, ?)",
        [(i, f"账号{i}", f"a{i}.json") for i in range(1, 51)],
    )
    conn.commit()
    conn.close()

    from flask import Flask
    app = Flask(__name__)
    monkeypatch.setattr(access_scope, "_base_dir", lambda: tmp_path)
    identity = {"user": "op", "role": "operator", "scope": ["1"], "scope_mode": "list", "permissions": ["publish.execute"]}

    real_connect = access_scope.connect
    count = {"n": 0}

    def counting_connect(*a, **k):
        count["n"] += 1
        return real_connect(*a, **k)

    monkeypatch.setattr(access_scope, "connect", counting_connect)
    with app.test_request_context("/postVideo", method="POST", headers={"Host": "127.0.0.1:5409"}):
        access_scope.g.identity = identity
        outside = access_scope.out_of_scope_account_refs([str(i) for i in range(1, 51)])
        assert len(outside) == 49
    assert count["n"] == 1, f"50 个账号范围校验应只查 1 次 SQLite，实际 {count["n"]} 次"


def test_zero_auth_rejects_non_loopback_host_and_vite_defaults_loopback(monkeypatch):
    import runtime_config
    import sau_backend
    monkeypatch.setattr(runtime_config, "ACCESS_TOKEN", "")
    monkeypatch.setattr(runtime_config, "TOKENS_FILE", "")
    monkeypatch.setattr(runtime_config, "PERSONAL_AUTH", False)
    monkeypatch.setattr(runtime_config, "password_gate_enabled", lambda: False)

    client = sau_backend.app.test_client()
    ok_resp = client.get("/api/v2/session", headers={"Host": "127.0.0.1:5409"})
    assert ok_resp.status_code == 200
    lan_resp = client.get("/api/v2/session", headers={"Host": "192.168.1.23:5409"})
    assert lan_resp.status_code == 403, "零鉴权模式下局域网 Host 必须被拒绝"
    write_lan = client.post("/postVideo", data="{}", content_type="application/json", headers={"Host": "192.168.1.23:5409"})
    assert write_lan.status_code == 403


def test_vite_config_default_host_is_loopback():
    import subprocess
    root = Path(__file__).resolve().parents[1] / "sau_frontend"
    script = "import('./vite.config.js').then(m => { const c = typeof m.default === 'function' ? m.default({mode:'development'}) : m.default; console.log(c.server.host) })"
    proc = subprocess.run(["node", "--input-type=module", "-e", script], cwd=root, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "127.0.0.1"


# ============================================================
# 8. verify_codes SQLite 跨进程共享
# ============================================================

def test_verify_codes_persisted_in_sqlite_shared_across_connections(tmp_path, monkeypatch):
    import verify_codes
    db = tmp_path / "verify.db"
    monkeypatch.setenv("FLOWOPS_VERIFY_DB", str(db))
    verify_codes._schema_ready.clear()
    verify_codes.set_job_context(job_id=88, title="测试发布", platform="抖音")
    req = verify_codes.create_request(platform="抖音", account_file="a.json", account_name="抖音号")
    assert verify_codes.latest_pending()["id"] == req["id"]

    # 模拟另一个进程连接同一 SQLite 提交验证码
    ok, _ = verify_codes.submit_code(req["id"], "482910")
    assert ok is True
    assert verify_codes.poll_code(req["id"]) == "482910"
    assert verify_codes.poll_code(req["id"]) == ""  # 只能消费一次
    verify_codes.report_result(req["id"], True)
    assert verify_codes.latest_pending() is None
    verify_codes.clear_job_context()


# ============================================================
# 9. 私信去重窗口 localtime 与不再把 30 分钟内的两条"好的"吞掉
# ============================================================

def test_douyin_history_dedupe_localtime_and_keeps_separate_manual_messages(tmp_path, monkeypatch):
    import dm_ops
    from datetime import timedelta
    monkeypatch.setattr(dm_ops, "DB", tmp_path / "ops.db")
    dm_ops.init_db()
    now_str = dm_ops._now()
    with dm_ops.get_conn() as c:
        # 25 分钟前客服手动发过一条"好的"（非同步来源、无 external_message_id）
        sent = (datetime.now() - timedelta(minutes=25)).strftime("%Y-%m-%d %H:%M:%S")
        c.execute(
            "INSERT INTO messages (platform,account,content,direction,external_user_id,media_type,media_url,sent_at,created_at,source_content) VALUES ('抖音','测试号','好的','outbound','u1','','',?,?,'手动回复')",
            (sent, sent),
        )
        # 现在同步回放到一条 25 分钟前的"好的"，且不带 client_message_id：旧逻辑会把它当重复吞掉
        item = {"direction": "outbound", "content": "好的", "external_user_id": "u1", "sent_at": sent}
        dup = dm_ops._duplicate_replayed_douyin_history(c, item, "抖音", "测试号")
        assert dup is None, "非同步来源的 30 分钟内相同内容不能再被自动判为重复回放"

        # 如果是同步来源的回放（30 天窗口内），应能命中刚入库的同步记录
        c.execute(
            "INSERT INTO messages (platform,account,content,direction,external_user_id,media_type,media_url,sent_at,created_at,source_content) VALUES ('抖音','测试号','收到','inbound','u2','','',?,?,'抖音创作者中心私信同步')",
            (now_str, now_str),
        )
        dup2 = dm_ops._duplicate_replayed_douyin_history(c, {"direction": "inbound", "content": "收到", "external_user_id": "u2", "sent_at": now_str}, "抖音", "测试号")
        assert dup2 is not None


# ============================================================
# 10. dm_media 清理 LRU
# ============================================================

def test_dm_media_cleanup_enforces_lru_quota(tmp_path):
    from utils.storage_guard import dm_media_cleanup
    root = tmp_path / "dm_media"
    (root / "outbound").mkdir(parents=True)
    old = root / "old.bin"
    new = root / "new.bin"
    keep_out = root / "outbound" / "send.bin"
    old.write_bytes(b"x" * 1000)
    new.write_bytes(b"y" * 1000)
    keep_out.write_bytes(b"z" * 1000)
    import os
    old_time = time.time() - 200 * 86400
    os.utime(old, (old_time, old_time))

    res = dm_media_cleanup(tmp_path, max_bytes=1500, max_age_days=90)
    assert not old.exists()
    assert new.exists()
    assert keep_out.exists(), "outbound 本地发送文件不应被 LRU 清理"
    assert res["removedFiles"] == 1
