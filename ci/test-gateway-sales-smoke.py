"""Run the smoke checker against a local ERP HTTP fixture."""
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "deploy/check-dev-api.sh"
ROUTES = {
    "procurement": "/api/v1/vendors", "auth": "/api/auth/login",
    "item": "/api/v1/items", "inventory": "/api/inventory/warehouses",
    "sales": "/api/v1/sales-orders", "notification": "/api/v1/notifications",
}


class Handler(BaseHTTPRequestHandler):
    def reply(self, body):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if self.path.startswith("/docs/"):
            domain = self.path.split("/")[-1]
            paths = {ROUTES[domain]: {"post" if domain == "auth" else "get": {}}}
            if domain == "sales":
                paths = self.server.sales_paths
            self.reply(json.dumps({"openapi": "3.0.0", "paths": paths}))
        elif self.path == "/swagger-ui/index.html":
            self.reply("swagger-ui-bundle")
        else:
            self.server.calls.append(self.path)
            data = [] if self.path == ROUTES["inventory"] else {"content": []}
            self.reply(json.dumps(getattr(self.server, "response", {"success": True, "error": None, "data": data})))

    def do_POST(self):
        self.reply(json.dumps({"employeeNumber": "tester", "role": "HQ_STAFF", "accessToken": "test"}))

    def log_message(self, *args):
        pass


class SalesSmoke(unittest.TestCase):
    def setUp(self):
        server = self.server = HTTPServer(("127.0.0.1", 0), Handler)
        server.calls = []
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.script = root / "check.sh"
        self.script.write_text(SCRIPT.read_text().replace("/opt/erp/smoke-headers", str(root)))
        for name in ("auth", "procurement"):
            (root / (name + "-login.json")).write_text('{"employeeNumber":"tester"}')

    def check(self, domain, paths, allow_empty=False):
        self.server.sales_paths = paths
        env = dict(os.environ, ERP_SMOKE_BASE="http://127.0.0.1:%d" % self.server.server_port,
                   ERP_EXPECT_EMPTY_SALES=str(allow_empty).lower())
        return subprocess.run(["sh", str(self.script), domain], env=env, capture_output=True, text=True)

    def test_page_contract(self):
        page = {"content": []}
        cases = [
            ({"success": True, "error": None, "data": page}, True),
            ({"success": False, "error": {"code": "FAILED"}, "data": page}, False),
            ({"success": True, "error": {"code": "FAILED"}, "data": page}, False),
            ({"success": True, "error": None, "data": {"content": None}}, False),
            ({"success": True, "data": page}, False),
            ({"data": page, "error": None}, False),
        ]
        for domain in ("item", "notification", "sales"):
            for response, accepted in cases:
                with self.subTest(domain=domain, response=response):
                    self.server.response = response
                    result = self.check("erp-" + domain, {ROUTES["sales"]: {"get": {}}})
                    self.assertEqual(result.returncode == 0, accepted, result.stderr)

    def test_item_peer_requires_200_and_success(self):
        root = self.script.parent
        docker = root / "docker"
        docker.write_text(
            "#!/bin/sh\n"
            "cat > /dev/null\n"
            "printf '%s\\n%s' \"$BODY\" \"$STATUS\"\n"
        )
        docker.chmod(0o755)
        for mode in ("router", "caller"):
            for status, success, accepted in (("200", True, True), ("200", False, False),
                                              ("201", True, False), ("302", True, False)):
                with self.subTest(mode=mode, status=status, success=success):
                    env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                               ERP_SMOKE_BASE="http://127.0.0.1:%d" % self.server.server_port,
                               BODY=json.dumps({"data": {"content": []}, "success": success, "error": None}),
                               STATUS=status)
                    result = subprocess.run(
                        ["sh", str(self.script), "erp-item", "item-peer", "item-blue", mode, "other", "curl"],
                        env=env, capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode == 0, accepted, result.stderr)

    def test_gateway_checks_sales_list(self):
        result = self.check("api-gateway", {ROUTES["sales"]: {"get": {}}})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(ROUTES["sales"] + "?size=10", self.server.calls)

    def test_gateway_rejects_empty_even_with_bootstrap_flag(self):
        result = self.check("api-gateway", {}, allow_empty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sales: no deployed API", result.stderr)

    def test_only_explicit_sales_bootstrap_accepts_empty(self):
        self.assertNotEqual(self.check("erp-sales", {}).returncode, 0)
        self.assertEqual(self.check("erp-sales", {}, allow_empty=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()
