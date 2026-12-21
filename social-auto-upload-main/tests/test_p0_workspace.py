from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from flask import Flask

import dm_ops
import access_scope
import conf
import p0p1_ops
import p0_workspace
import publish_jobs


class P0WorkspaceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        (cls.root / "db").mkdir(parents=True)
        cls.old = {
            "dm_db": dm_ops.DB,
            "dm_account_db": dm_ops.ACCOUNT_DB,
            "dm_backup": dm_ops.BACKUP_DIR,
            "publish_db": publish_jobs.DB,
            "workspace_base": p0_workspace.BASE_DIR,
            "latest_accounts": publish_jobs.latest_account_status,
            "active_pairs": dm_ops.active_account_pairs,
            "conf_base": conf.BASE_DIR,
            "scope_refs": access_scope.out_of_scope_account_refs,
        }
        dm_ops.DB = cls.root / "db" / "ops_center.db"
        dm_ops.ACCOUNT_DB = cls.root / "db" / "database.db"
        dm_ops.BACKUP_DIR = cls.root / "db" / "backups"
        publish_jobs.DB = cls.root / "db" / "publish_jobs.db"
        p0_workspace.BASE_DIR = cls.root
        publish_jobs.latest_account_status = lambda: []
        dm_ops.active_account_pairs = lambda: [("抖音", "测试号")]
        conf.BASE_DIR = cls.root
        access_scope.out_of_scope_account_refs = lambda refs: []

        dm_ops.init_db()
        publish_jobs.init_db()
        p0_workspace.ensure_schema()
        with dm_ops.get_conn() as conn:
            conn.execute(
                "INSERT INTO dm_contacts(platform,account,external_user_id,nickname,intent,stage,"
                "source_content,contact_info,first_seen_at,last_message_at,last_inbound_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("抖音", "测试号", "lead-1", "王姐", "high", "engaged", "暑期路线",
                 "wx-test", "2026-12-01 08:00:00", "2026-12-01 09:00:00",
                 "2026-12-01 09:00:00", "2026-12-01 09:00:00"),
            )
            contact_id = int(conn.execute("SELECT id FROM dm_contacts LIMIT 1").fetchone()[0])
            conn.execute(
                "INSERT INTO messages(platform,account,author,content,direction,status,contact_id,"
                "sent_at,sort_at,sort_order,ingested_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("抖音", "测试号", "王姐", "多少钱，想周五出发", "inbound", "new", contact_id,
                 "2026-12-01 09:00:00", "2026-12-01 09:00:00", 1, "2026-12-01 09:00:01"),
            )
            conn.execute(
                "INSERT INTO messages(platform,account,author,content,direction,status,delivery_status,"
                "contact_id,sent_at,sort_at,sort_order,ingested_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("抖音", "测试号", "我", "收到，我马上确认", "outbound", "replied", "sent",
                 contact_id, "2026-12-01 09:20:00", "2026-12-01 09:20:00", 2,
                 "2026-12-01 09:20:01"),
            )
            conn.commit()
        cls.contact_id = contact_id

        cls.app = Flask(__name__)
        cls.app.testing = True
        p0_workspace.register(cls.app)
        p0p1_ops.register(cls.app)
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        dm_ops.DB = cls.old["dm_db"]
        dm_ops.ACCOUNT_DB = cls.old["dm_account_db"]
        dm_ops.BACKUP_DIR = cls.old["dm_backup"]
        publish_jobs.DB = cls.old["publish_db"]
        p0_workspace.BASE_DIR = cls.old["workspace_base"]
        publish_jobs.latest_account_status = cls.old["latest_accounts"]
        dm_ops.active_account_pairs = cls.old["active_pairs"]
        conf.BASE_DIR = cls.old["conf_base"]
        access_scope.out_of_scope_account_refs = cls.old["scope_refs"]
        cls.tmp.cleanup()

    def test_lead_workbench_and_sla(self):
        response = self.client.get("/api/v2/leads/workbench?limit=10")
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertGreaterEqual(data["metrics"]["total"], 1)
        contact = next(item for item in data["items"] if item["id"] == self.contact_id)
        self.assertEqual(contact["first_response_minutes"], 20)

    def test_follow_up_creates_and_completes_work_item(self):
        due = (datetime.now() + timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
        response = self.client.put(
            f"/api/v2/leads/{self.contact_id}/follow-up",
            json={"owner": "local-admin", "nextFollowUpAt": due, "note": "确认报价"},
        )
        self.assertEqual(response.status_code, 200)
        items = self.client.get("/api/v2/workspace/items").get_json()["data"]["items"]
        follow = next(item for item in items if item["item_type"] == "lead_followup")
        self.assertEqual(follow["owner_name"], "本机运营")
        self.assertEqual(self.client.post(f"/api/v2/workspace/items/{follow['id']}/claim").status_code, 200)
        self.assertEqual(
            self.client.post(
                f"/api/v2/workspace/items/{follow['id']}/complete",
                json={"note": "已确认报价"},
            ).status_code,
            200,
        )
        done = self.client.get("/api/v2/workspace/items?scope=done").get_json()["data"]["items"]
        self.assertTrue(any(item["id"] == follow["id"] for item in done))

    def test_comment_classification_and_lead_conversion(self):
        self.assertEqual(p0_workspace.classify_comment("这个多少钱，可以预约吗")["intent_level"], "high")
        self.assertEqual(p0_workspace.classify_comment("骗子，避雷")["risk_level"], "negative")
        with dm_ops.get_conn() as conn:
            cursor = conn.execute(
                "INSERT INTO comment_items(platform,account,account_id,comment_id,source_id,"
                "source_title,author,content,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                ("抖音", "测试号", 1, "comment-1", "work-1", "暑期路线", "李女士",
                 "多少钱，可以直接预约吗", "2026-12-01 10:00:00"),
            )
            comment_id = int(cursor.lastrowid)
        response = self.client.post(f"/comments/{comment_id}/convert-to-lead", json={})
        self.assertEqual(response.status_code, 200, response.get_json())
        with dm_ops.get_conn() as conn:
            row = conn.execute("SELECT processing_status,converted_contact_id FROM comment_items WHERE id=?", (comment_id,)).fetchone()
        self.assertEqual(row["processing_status"], "converted")
        self.assertGreater(int(row["converted_contact_id"]), 0)

    def test_content_library_pagination_and_bulk_copy(self):
        from db_utils import connect

        db = self.root / "db" / "database.db"
        with connect(db, timeout=10) as conn:
            p0p1_ops._ensure_post_schema(conn)
            cursor = conn.execute(
                "INSERT INTO contents(title,body,files,created_by,updated_at) VALUES (?,?,?,?,?)",
                ("活动内容", "批量测试", "[]", "tester", "2026-12-01 10:00:00"),
            )
            content_id = int(cursor.lastrowid)
            conn.execute(
                "INSERT INTO content_variants(content_id,platform,title,body,tags,status) VALUES (?,?,?,?,?,?)",
                (content_id, "douyin", "活动内容", "批量测试", "[]", "draft"),
            )
            conn.commit()
        listing = self.client.get("/api/v2/posts?page=1&page_size=10&q=活动")
        self.assertEqual(listing.status_code, 200, listing.get_json())
        self.assertEqual(listing.get_json()["data"]["pagination"]["page"], 1)
        response = self.client.post("/api/v2/posts/bulk", json={"ids": [content_id], "action": "copy"})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["data"]["succeeded"], 1)
        with connect(db, timeout=10) as conn:
            self.assertGreaterEqual(conn.execute("SELECT COUNT(*) FROM contents").fetchone()[0], 2)

    def test_content_bulk_schedule_and_reschedule(self):
        from db_utils import connect

        db = self.root / "db" / "database.db"
        with connect(db, timeout=10) as conn:
            p0p1_ops._ensure_post_schema(conn)
            cursor = conn.execute(
                "INSERT INTO contents(title,body,files,created_by,review_required,updated_at) VALUES (?,?,?,?,?,?)",
                ("批量排期内容", "排期测试", '["batch-test.mp4"]', "tester", 0, "2026-12-01 11:00:00"),
            )
            content_id = int(cursor.lastrowid)
            conn.execute(
                "INSERT INTO content_variants(content_id,platform,title,body,tags,status) VALUES (?,?,?,?,?,?)",
                (content_id, "douyin", "批量排期内容", "排期测试", "[]", "draft"),
            )
            conn.commit()
        first_at = (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        response = self.client.post("/api/v2/posts/bulk", json={
            "ids": [content_id], "action": "schedule", "scheduledAt": first_at,
            "platforms": ["douyin"], "accounts": {"douyin": ["测试号"]},
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["data"]["succeeded"], 1)
        with publish_jobs.get_conn() as conn:
            job = conn.execute("SELECT id,status,result FROM jobs WHERE content_id=?", (content_id,)).fetchone()
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "scheduled", job["result"])
        next_at = (datetime.now() + timedelta(hours=4)).strftime("%Y-%m-%d %H:%M:%S")
        moved = self.client.post("/api/v2/posts/bulk", json={
            "ids": [content_id], "action": "reschedule", "scheduledAt": next_at,
        })
        self.assertEqual(moved.status_code, 200, moved.get_json())
        self.assertEqual(moved.get_json()["data"]["succeeded"], 1)


if __name__ == "__main__":
    unittest.main()
