# -*- coding: utf-8 -*-
"""抖音私信存量脏数据清理 / 重建 / 回滚。

问题背景
--------
抖音私信长期走 Playwright 解析创作者中心 DOM，消息身份用
``dy-sync-<sha1>``。DOM 给不出可靠时间（只有"昨天 / 20:37 / 刚刚"这类
相对文案），解析不出就回填"当前时刻"；虚拟列表回收节点还会把上一个
会话的正文读进下一个会话。结果是：

* 时间被伪造成同步时刻，一批会话共用同一个时间戳；
* 正文在会话之间串号（同一条视频占位出现在多个联系人下）。

本脚本把这些 DOM 抓取的消息移入**可回滚**的隔离表，清理依赖它们的
回复日志与空会话，重算会话聚合，并清掉同步水位，让下一轮"手动同步"
从 ``imapi.douyin.com`` 接口整段重建。

用法
----
    python tools/dm_rebuild_douyin.py                  # 只预览，不改数据
    python tools/dm_rebuild_douyin.py --apply --yes    # 执行（自动备份）
    python tools/dm_rebuild_douyin.py --restore --yes  # 从隔离表回滚
    python tools/dm_rebuild_douyin.py --apply --yes --account "陆大头账号1"

边界
----
* 只动 ``external_message_id LIKE 'dy-sync-%'``；``dy-im-%``（接口来源）
  和手工发送（外部 ID 为空）一律保留。
* 被清理的消息先整行 JSON 落进 ``dm_quarantine``，``--restore`` 可原样
  插回，不是物理销毁。
* 建议先停掉后端再执行，避免同步线程在清理过程中回插数据。
"""
from __future__ import annotations

import argparse
import json
import socket
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:  # Windows 控制台默认 GBK，中文输出会乱码
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

PLATFORM = "抖音"
DOM_PREFIX = "dy-sync-%"
API_PREFIX = "dy-im-%"
QUARANTINE_TABLE = "dm_quarantine"
REASON = "douyin_dom_scrape_poisoned"
BACKEND_PORTS = (5409, 8000)


# ---------------------------------------------------------------- 基础工具
def db_path() -> Path:
    try:
        from conf import BASE_DIR

        return Path(BASE_DIR) / "db" / "ops_center.db"
    except Exception:
        return PROJECT_ROOT / "db" / "ops_center.db"


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def backend_alive() -> list[int]:
    alive = []
    for port in BACKEND_PORTS:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.35)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                alive.append(port)
    return alive


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def resolve_account_id(account_name: str) -> str:
    """账号名 → 账号 id（游标表用 id 当 account_key）。"""
    if not account_name:
        return ""
    account_db = PROJECT_ROOT / "db" / "database.db"
    if not account_db.is_file():
        return ""
    try:
        with sqlite3.connect(str(account_db), timeout=10) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT id FROM user_info WHERE type=3 AND userName=?",
                (account_name,),
            ).fetchone()
        return str(row["id"]) if row else ""
    except sqlite3.Error:
        return ""


def confirm(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin or not sys.stdin.isatty():
        print("需要 --yes 确认（当前不是交互终端）。")
        return False
    try:
        return input(f"{prompt} 输入 yes 继续: ").strip().lower() in ("yes", "y")
    except EOFError:
        return False


# ---------------------------------------------------------------- 隔离表
def ensure_quarantine(conn: sqlite3.Connection) -> None:
    conn.execute(
        f"""CREATE TABLE IF NOT EXISTS {QUARANTINE_TABLE} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            original_table TEXT NOT NULL,
            original_id INTEGER NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            quarantined_at TEXT NOT NULL,
            payload TEXT NOT NULL,
            restored_at TEXT)"""
    )
    conn.execute(
        f"""CREATE INDEX IF NOT EXISTS idx_quarantine_lookup
            ON {QUARANTINE_TABLE}(original_table, original_id)"""
    )


# ---------------------------------------------------------------- 收集目标
def collect_targets(conn: sqlite3.Connection, account: str) -> list[dict]:
    sql = (
        "SELECT * FROM messages WHERE platform=? "
        "AND external_message_id LIKE ? AND COALESCE(external_message_id,'')<>''"
    )
    args: list = [PLATFORM, DOM_PREFIX]
    if account:
        sql += " AND account=?"
        args.append(account)
    sql += " ORDER BY id"
    return [dict(row) for row in conn.execute(sql, args)]


def collect_kept(conn: sqlite3.Connection, account: str) -> dict:
    """统计不会被清理的记录，执行前给用户一个底。"""
    where = "platform=?"
    args: list = [PLATFORM]
    if account:
        where += " AND account=?"
        args.append(account)

    def count(extra: str, extra_args: list) -> int:
        row = conn.execute(
            f"SELECT COUNT(*) FROM messages WHERE {where} {extra}",
            [*args, *extra_args],
        ).fetchone()
        return int(row[0] or 0)

    return {
        "接口来源(dy-im-)": count(
            "AND external_message_id LIKE ?", [API_PREFIX]
        ),
        "手工发送/外部ID为空": count(
            "AND COALESCE(external_message_id,'')=''", []
        ),
        "其他来源": count(
            "AND COALESCE(external_message_id,'')<>'' "
            "AND external_message_id NOT LIKE ? AND external_message_id NOT LIKE ?",
            [DOM_PREFIX, API_PREFIX],
        ),
    }


def contact_stats(conn: sqlite3.Connection, account: str) -> tuple[int, int]:
    where = "platform=?"
    args: list = [PLATFORM]
    if account:
        where += " AND account=?"
        args.append(account)
    contacts = int(
        conn.execute(
            f"SELECT COUNT(*) FROM dm_contacts WHERE {where}", args
        ).fetchone()[0]
        or 0
    )
    msgs = int(
        conn.execute(
            f"SELECT COUNT(*) FROM messages WHERE {where}", args
        ).fetchone()[0]
        or 0
    )
    return contacts, msgs


# ---------------------------------------------------------------- 备份
def backup_db(conn: sqlite3.Connection, path: Path) -> Path:
    out_dir = path.parent / "backups"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = out_dir / f"ops_center-before-dm-rebuild-{stamp}.db"
    dst = sqlite3.connect(str(target))
    try:
        conn.backup(dst)
    finally:
        dst.close()
    return target


# ---------------------------------------------------------------- 执行清理
def apply_cleanup(
    conn: sqlite3.Connection,
    rows: list[dict],
    account: str,
) -> dict:
    ids = [int(row["id"]) for row in rows]
    if not ids:
        return {"quarantined": 0, "deleted": 0, "logs": 0, "ghost_contacts": 0}

    ensure_quarantine(conn)
    stamp = now_text()
    conn.executemany(
        f"""INSERT INTO {QUARANTINE_TABLE}
            (original_table, original_id, reason, quarantined_at, payload)
            VALUES (?,?,?,?,?)""",
        [
            ("messages", int(row["id"]), REASON, stamp,
             json.dumps(row, ensure_ascii=False, default=str))
            for row in rows
        ],
    )

    conn.execute("CREATE TEMP TABLE IF NOT EXISTS _victims(id INTEGER PRIMARY KEY)")
    conn.execute("DELETE FROM _victims")
    conn.executemany("INSERT INTO _victims(id) VALUES(?)", [(i,) for i in ids])

    logs = conn.execute(
        """DELETE FROM dm_reply_logs
           WHERE inbound_message_id IN (SELECT id FROM _victims)
              OR outbound_message_id IN (SELECT id FROM _victims)"""
    ).rowcount
    deleted = conn.execute(
        "DELETE FROM messages WHERE id IN (SELECT id FROM _victims)"
    ).rowcount
    conn.execute("DELETE FROM _victims")

    ghosts = recompute_contacts(conn, account)
    return {
        "quarantined": len(rows),
        "deleted": int(deleted or 0),
        "logs": int(logs or 0),
        "ghost_contacts": ghosts,
    }


def recompute_contacts(conn: sqlite3.Connection, account: str) -> int:
    """按剩余消息重算会话聚合，删掉彻底空的幽灵会话。"""
    where = "platform=?"
    args: list = [PLATFORM]
    if account:
        where += " AND account=?"
        args.append(account)

    conn.execute(
        f"""UPDATE dm_contacts SET
            message_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=dm_contacts.id),
            unread_count=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=dm_contacts.id
                AND x.direction='inbound' AND x.status='new'),
            pending_delivery=(SELECT COUNT(*) FROM messages x WHERE x.contact_id=dm_contacts.id
                AND x.direction='outbound' AND x.delivery_status='ready'),
            first_seen_at=COALESCE((SELECT MIN(COALESCE(x.sent_at,x.created_at)) FROM messages x
                WHERE x.contact_id=dm_contacts.id), first_seen_at),
            last_message_at=COALESCE((SELECT MAX(COALESCE(x.sent_at,x.created_at)) FROM messages x
                WHERE x.contact_id=dm_contacts.id), last_message_at),
            last_inbound_at=(SELECT MAX(COALESCE(x.sent_at,x.created_at)) FROM messages x
                WHERE x.contact_id=dm_contacts.id AND x.direction='inbound')
            WHERE {where}""",
        args,
    )
    # 只有"没有任何消息 + 没有任何线索字段"的会话才删；带备注/标签/联系方式的一律保留。
    ghosts = conn.execute(
        f"""DELETE FROM dm_contacts WHERE {where} AND id IN (
              SELECT c.id FROM dm_contacts c
              WHERE NOT EXISTS (SELECT 1 FROM messages x WHERE x.contact_id=c.id)
                AND COALESCE(c.notes,'')='' AND COALESCE(c.tags,'')=''
                AND COALESCE(c.contact_info,'')='' AND COALESCE(c.company_name,'')=''
                AND COALESCE(c.budget,'')='' AND COALESCE(c.origin,'')=''
                AND COALESCE(c.travel_date,'')='' AND COALESCE(c.traveler_count,0)=0
           )""",
        args,
    ).rowcount
    return int(ghosts or 0)


# ---------------------------------------------------------------- 重置水位
def reset_watermarks(
    conn: sqlite3.Connection, account: str, account_id: str = "",
) -> dict:
    """清掉同步水位，让下一轮手动同步整段回补。

    ``dm_account_cursor`` / ``dm_account_schedule`` 用账号 id 作为
    ``account_key``；``dm_account_sync_state`` 用的是账号名。两者不能混。
    """
    result = {}
    result["history_markers"] = conn.execute(
        "DELETE FROM dm_meta WHERE key LIKE 'douyin_history%'"
    ).rowcount
    result["backfill_markers"] = conn.execute(
        "DELETE FROM dm_meta WHERE key LIKE 'douyin_history_backfill%'"
    ).rowcount

    state_sql = "DELETE FROM dm_account_sync_state WHERE platform=?"
    state_args: list = [PLATFORM]
    cursor_sql = "DELETE FROM dm_account_cursor WHERE platform=?"
    cursor_args: list = [PLATFORM]
    schedule_sql = "DELETE FROM dm_account_schedule WHERE platform=?"
    schedule_args: list = [PLATFORM]
    if account_id:
        cursor_sql += " AND account_key=?"
        cursor_args.append(account_id)
        schedule_sql += " AND account_key=?"
        schedule_args.append(account_id)
    if account:
        state_sql += " AND account_name=?"
        state_args.append(account)

    result["sync_state"] = conn.execute(state_sql, state_args).rowcount
    result["cursor"] = conn.execute(cursor_sql, cursor_args).rowcount
    result["schedule"] = conn.execute(schedule_sql, schedule_args).rowcount

    conn.execute(
        """UPDATE douyin_dm_sync_settings SET
            last_success_at='', last_started_at='', last_finished_at='',
            last_error='', last_scanned=0, last_imported=0,
            last_duplicates=0, last_skipped=0, last_failed=0,
            last_duration_ms=0, last_skip_reasons='{}',
            updated_at=CURRENT_TIMESTAMP
           WHERE id=1"""
    )
    result["settings_reset"] = 1
    return result


# ---------------------------------------------------------------- 回滚
def restore(conn: sqlite3.Connection, assume_yes: bool) -> int:
    ensure_quarantine(conn)
    rows = conn.execute(
        f"""SELECT * FROM {QUARANTINE_TABLE}
            WHERE original_table='messages' AND reason=? AND restored_at IS NULL
            ORDER BY id""",
        (REASON,),
    ).fetchall()
    if not rows:
        print("隔离表里没有待回滚的消息。")
        return 0
    print(f"待回滚消息：{len(rows)} 条")
    if not confirm("确认把隔离消息插回 messages？", assume_yes):
        print("已取消。")
        return 0

    columns = [r["name"] for r in conn.execute("PRAGMA table_info(messages)")]
    restored = 0
    for row in rows:
        try:
            payload = json.loads(row["payload"])
        except Exception:
            continue
        keys = [k for k in columns if k in payload and k != "id"]
        if not keys:
            continue
        placeholders = ",".join("?" for _ in keys)
        col_sql = ",".join(keys)
        try:
            conn.execute(
                f"INSERT OR IGNORE INTO messages ({col_sql}) VALUES ({placeholders})",
                [payload[k] for k in keys],
            )
        except sqlite3.Error as exc:
            print(f"  回滚 id={payload.get('id')} 失败: {exc}")
            continue
        conn.execute(
            f"UPDATE {QUARANTINE_TABLE} SET restored_at=? WHERE id=?",
            (now_text(), row["id"]),
        )
        restored += 1
    recompute_contacts(conn, "")
    return restored


# ---------------------------------------------------------------- 预览
def print_report(conn: sqlite3.Connection, rows: list[dict], account: str) -> None:
    kept = collect_kept(conn, account)
    contacts, msgs = contact_stats(conn, account)
    scope = f"账号={account}" if account else "全部抖音账号"
    print("=" * 68)
    print(f"抖音私信存量体检（{scope}）")
    print("=" * 68)
    print(f"会话总数       : {contacts}")
    print(f"消息总数       : {msgs}")
    print()
    print(f"[将清理] DOM 抓取（{DOM_PREFIX}）: {len(rows)} 条")
    by_source: dict[str, int] = {}
    for row in rows:
        key = str(row.get("source_content") or "(空)")
        by_source[key] = by_source.get(key, 0) + 1
    for key, count in sorted(by_source.items(), key=lambda x: -x[1]):
        print(f"    {count:>5}  {key}")

    dup: dict[str, set] = {}
    for row in rows:
        text = str(row.get("content") or "").strip()
        if text:
            dup.setdefault(text, set()).add(row.get("contact_id"))
    cross = [(t, len(c)) for t, c in dup.items() if len(c) > 1]
    if cross:
        print(f"    串号正文（同一句出现在多个会话）: {len(cross)} 组，例如：")
        for text, count in sorted(cross, key=lambda x: -x[1])[:5]:
            preview = text.replace("\n", " ")[:38]
            print(f"        {count} 个会话  {preview}")

    stamps: dict[str, set] = {}
    for row in rows:
        stamps.setdefault(str(row.get("created_at") or ""), set()).add(
            row.get("contact_id")
        )
    clustered = [(s, len(c)) for s, c in stamps.items() if len(c) >= 5]
    if clustered:
        print(f"    时间戳塌缩（同一时刻覆盖多个会话）: {len(clustered)} 处")
        for stamp, count in sorted(clustered)[:6]:
            print(f"        {stamp}  →  {count} 个会话")
    print()
    print("[保留不动]")
    for label, count in kept.items():
        print(f"    {count:>5}  {label}")
    print()


# ---------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(
        description="抖音私信 DOM 脏数据清理 / 重建 / 回滚",
    )
    parser.add_argument("--apply", action="store_true", help="执行清理（默认只预览）")
    parser.add_argument("--restore", action="store_true", help="从隔离表回滚")
    parser.add_argument("--account", default="", help="只处理指定账号名")
    parser.add_argument("--yes", action="store_true", help="跳过确认")
    parser.add_argument("--no-backup", action="store_true", help="跳过备份（不推荐）")
    args = parser.parse_args()

    path = db_path()
    if not path.is_file():
        print(f"数据库不存在: {path}")
        return 2
    print(f"数据库: {path}")

    alive = backend_alive()
    if alive and (args.apply or args.restore):
        ports = "、".join(str(p) for p in alive)
        print(f"检测到后端仍在运行（端口 {ports}）。")
        print("建议先停掉后端再执行，避免同步线程在清理过程中回插数据。")
        if not confirm("仍然继续？", args.yes):
            return 3

    conn = connect(path)
    try:
        if args.restore:
            print("=" * 68)
            print("回滚模式")
            print("=" * 68)
            count = restore(conn, args.yes)
            conn.commit()
            print(f"已回滚 {count} 条消息。")
            return 0

        rows = collect_targets(conn, args.account)
        print_report(conn, rows, args.account)

        if not args.apply:
            print("当前是预览模式，未改动任何数据。")
            print("执行清理：python tools/dm_rebuild_douyin.py --apply --yes")
            return 0

        if not rows:
            print("没有需要清理的 DOM 消息。")
            return 0
        if not confirm(f"确认清理并隔离上述 {len(rows)} 条消息？", args.yes):
            print("已取消。")
            return 0

        backup_file = None
        if not args.no_backup:
            backup_file = backup_db(conn, path)
            print(f"已备份: {backup_file}")

        account_id = resolve_account_id(args.account) if args.account else ""
        result = apply_cleanup(conn, rows, args.account)
        watermarks = reset_watermarks(conn, args.account, account_id)
        conn.commit()

        print()
        print("=" * 68)
        print("清理完成")
        print("=" * 68)
        print(f"隔离入库   : {result['quarantined']}")
        print(f"删除消息   : {result['deleted']}")
        print(f"清理回复日志: {result['logs']}")
        print(f"删除空会话 : {result['ghost_contacts']}")
        print(f"重置水位   : {watermarks}")
        if backup_file:
            print(f"备份文件   : {backup_file}")
        contacts, msgs = contact_stats(conn, args.account)
        print(f"清理后剩余 : {contacts} 个会话 / {msgs} 条消息")
        print()
        print("下一步：在私信中心点「同步全部私信」，或调用 POST /dm/sync/run 触发深扫，")
        print("        由 imapi.douyin.com 接口整段重建。")
        print("回滚：python tools/dm_rebuild_douyin.py --restore --yes")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
