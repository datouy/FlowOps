# -*- coding: utf-8 -*-
"""本地回环验证 download_item：不走公网，验证 下载→file_records→回写 hub_items 全链路。

跑法：python _verify_hub_download.py   （结束后自动清理测试痕迹）
"""
from __future__ import annotations

import http.server
import socketserver
import threading
from pathlib import Path

import material_hub as hub
from db_utils import connect

SAMPLE = b"\x89PNG\r\n\x1a\n" + b"hub-download-selftest" * 32


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(SAMPLE)))
        self.end_headers()
        self.wfile.write(SAMPLE)

    def log_message(self, *args):
        pass


def main() -> int:
    failures: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        if not cond:
            failures.append(f"{name} {detail}".strip())
        print(f"[{'ok' if cond else 'FAIL'}] {name} {detail}")

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as srv:
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()

        # 造一条测试素材条目，直链指向本地回环
        item = hub.make_item(
            platform="douyin",
            item_id="hub-selftest-0001",
            media_type="image",
            title="漓江下载自检",
            cover_url=f"http://127.0.0.1:{port}/x.png",
            media_url=f"http://127.0.0.1:{port}/x.png",
            page_url=f"http://127.0.0.1:{port}/page",
            keyword="漓江_download_selftest",
        )
        hub.upsert_items([item])

        result = hub.download_item("douyin", "hub-selftest-0001", uploaded_by="hub-selftest")
        check("下载返回 ok", bool(result.get("ok")), str(result)[:120])
        path = Path(result.get("local_path") or "")
        check("文件落盘", path.is_file() and path.stat().st_size == len(SAMPLE), str(path))
        check("落在 uploadFile/hub 下", "uploadFile" in str(path) and "hub" in str(path), str(path))

        mid = int(result.get("material_id") or 0)
        with connect(hub.DB, timeout=30) as c:
            row = c.execute("SELECT filename, filesize, file_path, md5, tags FROM file_records WHERE id=?",
                            (mid,)).fetchone()
            back = c.execute("SELECT local_path, material_id FROM hub_items WHERE item_id=?",
                             ("hub-selftest-0001",)).fetchone()
        check("写入 file_records", row is not None, str(mid))
        if row:
            check("素材标签带平台", "douyin" in str(row["tags"]), str(row["tags"]))
            check("素材路径一致", Path(row["file_path"]) == path, str(row["file_path"]))
            check("md5 已算", len(str(row["md5"])) == 32, str(row["md5"]))
        check("回写 hub_items", back and int(back["material_id"]) == mid, str(dict(back) if back else None))

        # 幂等：再下一次应 skipped
        again = hub.download_item("douyin", "hub-selftest-0001")
        check("重复下载跳过", bool(again.get("skipped")), str(again)[:80])

        srv.shutdown()

    # ---- 清理 ----
    with connect(hub.DB, timeout=30) as c:
        row = c.execute("SELECT material_id FROM hub_items WHERE item_id=?", ("hub-selftest-0001",)).fetchone()
        if row and int(row["material_id"] or 0):
            c.execute("DELETE FROM file_records WHERE id=?", (int(row["material_id"]),))
        c.execute("DELETE FROM hub_items WHERE item_id=?", ("hub-selftest-0001",))
    leftover = [p for p in (hub.HUB_DOWNLOAD_DIR / "douyin").glob("漓江下载自检_*")] if hub.HUB_DOWNLOAD_DIR.exists() else []
    for p in leftover:
        try:
            p.unlink()
        except OSError:
            pass
    print(f"[ok] 清理完成（文件 {len(leftover)} 个）")

    print("\n=== download verify", "PASS" if not failures else f"FAIL ({len(failures)})", "===")
    for f in failures:
        print(" -", f)
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
