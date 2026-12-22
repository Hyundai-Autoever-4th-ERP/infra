#!/usr/bin/env python3
"""Exercise the ten-minute probe against loopback only, with fake accounts."""
import contextlib
import fcntl
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[2] / "monitoring/collectors/business-probe.py"
spec = importlib.util.spec_from_file_location("probe", script)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)

STAFF = "staff-private"
ADMIN = "admin-private"
PASSWORD = "password-private"
ME = "/api/users/me"
USERS = "/api/users?page=0&size=20"
ITEM = "/api/v1/items?size=1"
NOTIFICATION = "/api/v1/notifications?size=1"


class Handler(BaseHTTPRequestHandler):
    def respond(self, target, data):
        self.server.calls.append(target)
        self.send_response(self.server.status.get(target, 200))
        self.send_header("Location", "/unexpected")
        self.end_headers()
        body = self.server.override.get(target, {"success": True, "error": None, "data": data})
        self.wfile.write(json.dumps(body).encode())

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path != "/api/auth/login" or request["password"] != PASSWORD:
            self.send_error(400)
            return
        account = request["employeeNumber"]
        self.respond(account, {"employeeNumber": account, "role": "ADMIN" if account == ADMIN else "HQ_STAFF",
                               "accessToken": "token-" + account, "passwordChangeRequired": False})

    def do_GET(self):
        expected = ADMIN if self.path == USERS else STAFF
        if self.headers.get("Authorization") != "Bearer token-" + expected:
            self.send_error(403)
            return
        user = {"employeeNumber": STAFF, "role": "HQ_STAFF", "userStatus": "ACTIVE"}
        page = {"content": [], "page": 0, "size": 1, "totalPages": 0, "totalElements": 0}
        self.respond(self.path, {ME: user, USERS: {"content": [user]}, ITEM: page, NOTIFICATION: page}.get(self.path))

    def log_message(self, *args):
        pass


class BusinessProbe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        overrides = patch.multiple(probe, ERP=root, STATE=root/"state.json", METRICS=root/"business.prom")
        overrides.start()
        self.addCleanup(overrides.stop)
        self.server.status = {}
        self.server.calls = []
        self.server.override = {}

        def local(host, timeout):
            self.assertEqual(host, "cog-erp.duckdns.org")
            return http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=timeout)

        override = patch.object(probe.http.client, "HTTPSConnection", local)
        override.start()
        self.addCleanup(override.stop)
        self.lock = root / ".deploy.lock"
        self.lock.touch()
        folder = root / "smoke-headers"
        folder.mkdir()
        self.staff = folder / "auth-profile-login.json"
        self.admin = folder / "auth-admin-login.json"
        for file, account in ((self.staff, STAFF), (self.admin, ADMIN)):
            file.write_text(json.dumps({"employeeNumber": account, "password": PASSWORD}))
            file.chmod(0o600)

    def run_probe(self, now=10000):
        logs = io.StringIO()
        with patch.object(probe.time, "time", return_value=now), \
                contextlib.redirect_stderr(logs), contextlib.redirect_stdout(logs):
            probe.main()
        public = probe.METRICS.read_text()
        for secret in (STAFF, ADMIN, PASSWORD, "token-", "response-private"):
            self.assertNotIn(secret, public + probe.STATE.read_text() + logs.getvalue())
        self.assertEqual(probe.STATE.stat().st_mode & 0o777, 0o600)
        self.assertEqual(probe.METRICS.stat().st_mode & 0o777, 0o644)
        return {label: int(value) for label, value in (line.split() for line in public.splitlines()
                                                     if not line.startswith("#"))}

    def test_one_login_per_account_and_four_reads(self):
        values = self.run_probe()
        self.assertEqual(self.server.calls, [STAFF, ME, ITEM, NOTIFICATION, ADMIN, USERS])
        self.assertEqual(values["erp_business_probe_timestamp_seconds"], 10000)
        for name in ("profile_login", "profile", "item", "notification", "admin_login", "users"):
            self.assertEqual(values[f'erp_business_probe_success{{check="{name}"}}'], 1)

    def test_fail_twice_then_recover(self):
        self.server.status[USERS] = 500
        self.server.override[USERS] = "response-private"
        key = 'erp_business_probe_consecutive_failures{check="users"}'
        self.assertEqual(self.run_probe()[key], 1)
        second = self.run_probe(10600)
        self.assertEqual(second[key], 2)
        self.assertEqual(second['erp_business_probe_success{check="profile"}'], 1)
        self.server.status[ADMIN] = 503
        skipped = self.run_probe(11200)
        self.assertNotIn('erp_business_probe_success{check="users"}', skipped)
        self.assertEqual(skipped[key], 2)
        self.server.status.clear()
        self.server.override.clear()
        self.assertEqual(self.run_probe(11800)[key], 0)

    def test_rejected_login_pauses_until_replacement(self):
        self.server.status[STAFF] = 401
        self.run_probe()
        self.server.status.clear()
        second = self.run_probe(10600)
        self.assertEqual(self.server.calls.count(STAFF), 1)
        self.assertEqual(self.server.calls.count(USERS), 2)
        self.assertNotIn(ME, self.server.calls)
        self.assertEqual(second['erp_business_probe_consecutive_failures{check="profile_login"}'], 2)
        key = 'erp_business_probe_login_paused{check="profile_login"}'
        self.assertEqual(second[key], 1)
        old = self.staff.rename(self.staff.with_suffix(".old"))
        self.staff.write_bytes(old.read_bytes())
        self.staff.chmod(0o600)
        self.assertEqual(self.run_probe(11200)[key], 0)
        self.assertEqual(self.server.calls.count(STAFF), 2)

    def test_rejected_login_in_http_200_envelope_is_not_retried(self):
        self.server.override[ADMIN] = {"success": False, "error": "response-private"}
        self.run_probe()
        self.run_probe(10600)
        self.assertEqual(self.server.calls.count(ADMIN), 1)
        self.assertNotIn(USERS, self.server.calls)

    def test_rate_limit_pauses_for_one_hour(self):
        self.server.status[ADMIN] = 429
        self.run_probe()
        self.server.status.clear()
        self.run_probe(13599)
        self.assertEqual(self.server.calls.count(ADMIN), 1)
        self.run_probe(13600)
        self.assertEqual(self.server.calls.count(ADMIN), 2)

    def test_no_redirect_wrong_identity_malformed_response(self):
        self.server.status[ITEM] = 302
        self.server.override[NOTIFICATION] = {"success": True, "error": None, "data": {"content": []}}
        self.server.override[ME] = {"success": True, "error": None, "data": {
            "employeeNumber": ADMIN, "role": "HQ_STAFF", "userStatus": "ACTIVE"}}
        self.server.override[ADMIN] = {"employeeNumber": ADMIN, "role": "HQ_STAFF", "accessToken": "token"}
        values = self.run_probe()
        for name in ("profile", "admin_login", "item", "notification"):
            self.assertEqual(values[f'erp_business_probe_success{{check="{name}"}}'], 0)
        self.assertNotIn("/unexpected", self.server.calls)
        self.assertNotIn(USERS, self.server.calls)

    def test_refuses_unsafe_or_missing_local_credentials(self):
        self.staff.chmod(0o644)
        self.admin.unlink()
        self.run_probe()
        self.staff.chmod(0o600)
        self.admin.symlink_to(self.staff)
        self.staff.write_text("not JSON")
        self.run_probe()
        self.assertEqual(self.server.calls, [])

    def test_busy_or_pending_release_does_not_reset_failures_or_timestamp(self):
        self.server.status[ITEM] = 500
        before = self.run_probe()
        self.server.calls.clear()
        with self.lock.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.run_probe(10600), before)
        (probe.ERP / ".gateway-release").write_text("a b c pending d")
        self.assertEqual(self.run_probe(11200), before)
        bg = probe.ERP / "blue-green"
        bg.mkdir()
        (bg / "enabled").touch()
        (bg / "transition.json").touch()
        self.assertEqual(self.run_probe(11800), before)
        self.assertEqual(self.server.calls, [])


if __name__ == "__main__":
    unittest.main()
