"""Synthetic-only checks. Run manually; no Discord, FunPay or Roblox access."""
import concurrent.futures
import http.client
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import db


class LicenseTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.previous_path = db.DB_PATH
        db.DB_PATH = Path(self.directory.name) / "synthetic.db"
        db.init()
        self.hwid = "a" * 64

    def tearDown(self):
        db.DB_PATH = self.previous_path
        self.directory.cleanup()

    def registered(self, order="synthetic-order", owner="100001", login="test_user"):
        key = db.gen_key(order)
        self.assertTrue(db.redeem_key(key, owner))
        self.assertEqual(db.register(owner, login, "unique-test-password"), (db.sha(key), None))
        return key

    def test_idempotent_concurrent_order_and_owner(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            keys = list(pool.map(lambda _: db.gen_key("same-synthetic-order"), range(16)))
        self.assertEqual(len(set(keys)), 1)
        self.assertTrue(db.redeem_key(keys[0], "100001"))
        self.assertTrue(db.redeem_key(keys[0], "100001"))
        self.assertFalse(db.redeem_key(keys[0], "100002"))

    def test_registration_without_key_and_duplicate(self):
        self.assertEqual(db.register("100001", "test_user", "test-password")[1], "no_key")
        self.registered()
        self.assertEqual(db.register("100001", "another", "test-password")[1], "already_registered")
        key = db.gen_key("other")
        db.redeem_key(key, "100002")
        self.assertEqual(db.register("100002", "TEST_USER", "test-password")[1], "login_taken")

    def test_binding_rotation_reset_and_revocation(self):
        key = self.registered()
        token, error = db.login("TEST_USER", "unique-test-password", self.hwid)
        self.assertIsNone(error)
        self.assertTrue(db.verify(token, self.hwid))
        self.assertEqual(db.login("test_user", "unique-test-password", "b" * 64)[1], "hwid_mismatch")
        second, _ = db.login("test_user", "unique-test-password", self.hwid)
        self.assertFalse(db.verify(token, self.hwid))
        self.assertTrue(db.verify(second, self.hwid))
        self.assertEqual(db.reset_hwid("100001", 24), "ok")
        self.assertFalse(db.verify(second, self.hwid))
        self.assertTrue(db.reset_hwid("100001", 24).startswith("cooldown:"))
        third, error = db.login("test_user", "unique-test-password", "b" * 64)
        self.assertIsNone(error)
        db.revoke(key)
        self.assertFalse(db.verify(third, "b" * 64))
        self.assertFalse(db.has_active_key("100001"))

    def test_expiry_logout_and_invalid_data(self):
        self.registered()
        token, _ = db.login("test_user", "unique-test-password", self.hwid)
        with db.conn(write=True) as c:
            c.execute("UPDATE accounts SET session_expires_at=?", (int(time.time()) - 1,))
        self.assertFalse(db.verify(token, self.hwid))
        token, _ = db.login("test_user", "unique-test-password", self.hwid)
        self.assertTrue(db.logout(token, self.hwid))
        self.assertFalse(db.verify(token, self.hwid))
        self.assertEqual(db.login("test_user", "wrong-password", self.hwid)[1], "invalid_credentials")
        self.assertFalse(db.verify("bad", self.hwid))
        self.assertFalse(db.check_pw("test-password", "corrupt"))
        self.assertEqual(db.register("100002", "юзер", "test-password")[1], "invalid_login")

    def test_old_schema_additive_migration(self):
        old = Path(self.directory.name) / "old.db"
        # sqlite3's own context manager commits but keeps the handle open, which
        # blocks TemporaryDirectory.cleanup() on Windows.
        with closing(sqlite3.connect(old)) as c:
            c.execute("""CREATE TABLE accounts(key TEXT PRIMARY KEY,discord_id TEXT,login TEXT UNIQUE COLLATE NOCASE,
                pw_hash TEXT,hwid TEXT,token_hash TEXT,last_reset INTEGER DEFAULT 0,created_at INTEGER)""")
            c.execute("INSERT INTO accounts(key,login) VALUES('synthetic-legacy-key','legacy')")
            c.commit()
        db.DB_PATH = old
        db.init()
        with db.conn() as c:
            row = c.execute("SELECT login,session_expires_at FROM accounts").fetchone()
            self.assertEqual(tuple(row), ("legacy", 0))

    def test_http_flow(self):
        if importlib.util.find_spec("dotenv") is None:
            self.skipTest("Install Opossum-sell/requirements.txt for HTTP checks")
        import api
        self.registered()
        secret = "SYNTHETIC_ONLY_" + "x" * 40
        server = api.Server(("127.0.0.1", 0), secret, 86400)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def post(path, body, headers=None):
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                client.request("POST", path, json.dumps(body),
                               {"Content-Type": "application/json", **(headers or {})})
                response = client.getresponse()
                return response.status, json.loads(response.read())
            finally:
                client.close()

        try:
            self.assertEqual(post("/admin/generate_key", {"order_id": "blocked"})[0], 401)
            status, issued = post("/admin/generate_key", {"order_id": "http-synthetic"},
                                  {"X-Admin-Secret": secret})
            self.assertEqual(status, 200)
            self.assertTrue(db.KEY_RE.fullmatch(issued["key"]))
            status, logged = post("/v1/login", {"login": "test_user",
                "password": "unique-test-password", "hwid": self.hwid})
            self.assertEqual(status, 200)
            auth = {"Authorization": "Bearer " + logged["token"]}
            self.assertEqual(post("/v1/verify", {"hwid": self.hwid}, auth)[0], 200)
            self.assertEqual(post("/v1/logout", {"hwid": self.hwid}, auth)[0], 200)
            self.assertEqual(post("/v1/verify", {"hwid": self.hwid}, auth)[0], 401)
            self.assertEqual(post("/v1/login?token=forbidden", {})[0], 404)
        finally:
            server.shutdown()
            thread.join()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
