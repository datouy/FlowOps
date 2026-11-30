# -*- coding: utf-8 -*-
"""素材管理扩展：标签、MD5 去重。"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta
from pathlib import Path

from flask import jsonify, request

from conf import BASE_DIR
from db_utils import connect, record_schema_version

DB = Path(BASE_DIR) / "db" / "database.db"


def get_conn():
    return connect(DB, timeout=30)


#: file_records 基表定义，与 ``db/createTable.py`` 保持一致。
#: 全新环境（没有 db/database.db）里 material_ops 是最先被 import 的建表方，
#: 基表不存在时 PRAGMA 只会拿到空列集，后面的 ALTER 直接抛 no such table。
BASE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS file_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    filesize REAL,
    upload_time DATETIME DEFAULT CURRENT_TIMESTAMP,
    file_path TEXT,
    uploaded_by TEXT NOT NULL DEFAULT ''
)
"""


def init_db():
    with get_conn() as c:
        c.execute(BASE_SCHEMA_SQL)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(file_records)").fetchall()}
        if "tags" not in cols:
            c.execute("ALTER TABLE file_records ADD COLUMN tags TEXT DEFAULT ''")
        if "md5" not in cols:
            c.execute("ALTER TABLE file_records ADD COLUMN md5 TEXT DEFAULT ''")
        if "uploaded_by" not in cols:
            c.execute("ALTER TABLE file_records ADD COLUMN uploaded_by TEXT NOT NULL DEFAULT ''")
        c.execute("CREATE INDEX IF NOT EXISTS idx_file_md5 ON file_records(md5)")
        record_schema_version(c, "material_ops", 2)


init_db()


def file_md5(path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def duplicate_count(md5: str) -> int:
    with get_conn() as c:
        return c.execute("SELECT COUNT(*) FROM file_records WHERE md5=? AND md5!=''", (md5,)).fetchone()[0]


def _audit(action: str, target: str, detail: str = "") -> None:
    try:
        import access_scope
        import rbac_audit

        rbac_audit.record_audit(
            action,
            target,
            detail,
            actor=access_scope.current_actor("local-admin"),
        )
    except Exception:
        pass


def record_upload(
    filename: str,
    filesize: float,
    file_path: str,
    md5: str,
    tags: str = "",
    *,
    uploaded_by: str = "",
) -> int:
    """统一写入素材记录，保证新上传都有操作人。"""
    with get_conn() as c:
        cur = c.execute(
            "INSERT INTO file_records "
            "(filename, filesize, file_path, md5, tags, uploaded_by) "
            "VALUES (?,?,?,?,?,?)",
            (
                str(filename),
                round(float(filesize), 2),
                str(file_path),
                str(md5),
                str(tags or ""),
                str(uploaded_by or ""),
            ),
        )
        record_id = int(cur.lastrowid)
    _audit(
        "material.upload",
        str(record_id),
        f"filename={filename};path={file_path};md5={md5}",
    )
    return record_id

def _used_names() -> set:
    used = set()
    try:
        path = Path(BASE_DIR) / "db" / "publish_jobs.db"
        if path.exists():
            c = connect(path)
            try:
                for (files,) in c.execute("SELECT files FROM publish_records"):
                    for name in str(files or "").split(","):
                        name = name.strip()
                        if name:
                            used.add(name)
            finally:
                c.close()
    except Exception:
        pass
    return used


def unused_materials(days: int = 30) -> list:
    used = _used_names()
    rows = []
    with get_conn() as c:
        items = c.execute("SELECT * FROM file_records ORDER BY id DESC").fetchall()
    cutoff = datetime.now() - timedelta(days=max(0, int(days)))
    for r in items:
        name = r["file_path"] or ""
        if name in used:
            continue
        try:
            uploaded = datetime.fromisoformat(str(r["upload_time"]))
        except Exception:
            uploaded = datetime.now()
        if uploaded > cutoff:
            continue
        path = Path(BASE_DIR) / "videoFile" / name
        size = path.stat().st_size if path.exists() else 0
        d = dict(r)
        d["size"] = size
        d["exists"] = path.exists()
        rows.append(d)
    return rows



def register(app):
    @app.route("/materials/tags", methods=["PUT"])
    def set_material_tags():
        data = request.get_json(force=True) or {}
        mid = data.get("id")
        tags = data.get("tags", "")
        if not mid:
            return jsonify({"code": 400, "msg": "id required"}), 400
        with get_conn() as c:
            c.execute("UPDATE file_records SET tags=? WHERE id=?", (tags, mid))
        _audit("material.tags", str(mid), f"tags={tags}")
        return jsonify({"code": 200, "msg": "ok"})

    @app.route("/materials/duplicates", methods=["GET"])
    def list_duplicates():
        with get_conn() as c:
            rows = c.execute("""SELECT md5, COUNT(*) n, GROUP_CONCAT(filename, ' | ') names
                FROM file_records WHERE md5!='' GROUP BY md5 HAVING COUNT(*)>1""").fetchall()
        return jsonify({"code": 200, "data": [dict(r) for r in rows], "msg": None})

    @app.route("/materials/unused", methods=["GET"])
    def list_unused():
        days = request.args.get("days", 30)
        items = unused_materials(int(days))
        return jsonify({"code": 200, "data": items, "msg": None,
                        "total_size": sum(i["size"] for i in items)})

    @app.route("/materials/cleanup", methods=["POST"])
    def cleanup_materials():
        data = request.get_json(force=True) or {}
        days = int(data.get("days", 30))
        ids = data.get("ids")
        candidates = {int(i["id"]): i for i in unused_materials(days)}
        if ids:
            targets = [candidates[int(i)] for i in ids if int(i) in candidates]
        else:
            targets = list(candidates.values())
        removed = []
        errors = []
        with get_conn() as c:
            for item in targets:
                path = Path(BASE_DIR) / "videoFile" / item["file_path"]
                try:
                    if path.exists():
                        path.unlink()
                    c.execute("DELETE FROM file_records WHERE id=?", (item["id"],))
                    removed.append({"id": item["id"], "filename": item["filename"], "size": item["size"]})
                except Exception as exc:
                    errors.append({"id": item["id"], "error": str(exc)[:120]})
        _audit(
            "material.cleanup",
            ",".join(str(item["id"]) for item in removed),
            f"days={days};removed={len(removed)};errors={len(errors)}",
        )
        return jsonify({"code": 200, "data": {"removed": removed, "errors": errors}, "msg": "ok"})

