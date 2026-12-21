"""Run the smoke checker against a local ERP HTTP fixture."""
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import shutil
import subprocess
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "deploy/check-dev-api.sh"
ROUTES = {
    "procurement": "/api/v1/vendors", "auth": "/api/auth/login",
    "item": "/api/v1/items", "inventory": "/api/inventory/warehouses",
    "sales": "/api/v1/sales-orders", "notification": "/api/v1/notifications",
}
PUBLIC_ROUTES = {
    "item": "/api/items", "notification": "/api/notifications",
    "procurement": "/api/vendors", "sales": "/api/sales-orders",
}


def list_query(domain):
    return "?size=10" if domain == "sales" else "?size=1"


def page(content=None):
    rows = [] if content is None else content
    return {"content": rows, "page": 0, "size": 1, "totalElements": len(rows), "totalPages": len(rows)}


USER = {"employeeNumber": "tester", "role": "HQ_STAFF", "userStatus": "ACTIVE"}
ADMIN_PATH = "/api/users?page=0&size=20"


class Handler(BaseHTTPRequestHandler):
    def reply(self, body):
        self.send_response(self.server.status.get(self.path, 200))
        for name, value in self.server.headers.get(self.path, self.server.default_headers):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self):
        if self.path == "/v3/api-docs" or self.path.startswith("/docs/"):
            domain = self.server.candidate if self.path == "/v3/api-docs" else self.path.split("/")[-1]
            default = {ROUTES[domain]: {"post" if domain == "auth" else "get": {}}}
            paths = self.server.paths.get(domain, default)
            self.reply(json.dumps({"openapi": "3.0.0", "paths": paths}))
        elif self.path == "/swagger-ui/index.html":
            self.reply("swagger-ui-bundle")
        else:
            self.server.calls.append(self.path)
            self.server.auth[self.path] = self.headers.get("Authorization")
            data = [] if self.path == ROUTES["inventory"] else page()
            if self.path == "/api/users/me":
                data = self.server.profile
            elif self.path == ADMIN_PATH:
                data = self.server.users
            self.reply(json.dumps(getattr(self.server, "response", {"success": True, "error": None, "data": data})))

    def do_POST(self):
        self.server.logins += 1
        login = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        account = login["employeeNumber"]
        role = self.server.admin_role if account == "test-admin" else "HQ_STAFF"
        self.reply(json.dumps({"employeeNumber": account, "role": role, "accessToken": "secret-" + account,
                                    "passwordChangeRequired": getattr(self.server, "pending", False)}))

    def log_message(self, *args):
        pass


class SalesSmoke(unittest.TestCase):
    def setUp(self):
        server = self.server = HTTPServer(("127.0.0.1", 0), Handler)
        server.calls = []
        server.logins = 0
        server.paths = {}
        server.status = {}
        server.auth = {}
        server.headers = {}
        server.default_headers = []
        server.profile = USER
        server.users = {"content": [USER]}
        server.admin_role = "ADMIN"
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
        shutil.copyfile(SCRIPT.with_name("slot_check.py"), root / "slot_check.py")
        for name in ("auth", "procurement"):
            (root / (name + "-login.json")).write_text('{"employeeNumber":"tester"}')

        self.profile = root / "auth-profile-login.json"
        self.profile.write_text('{"employeeNumber":"tester"}')
        self.admin = root / "auth-admin-login.json"
        self.admin.write_text('{"employeeNumber":"test-admin"}')

    def check(self, domain, paths=None, allow_empty=False, slot=""):
        if paths is not None:
            self.server.paths["sales"] = paths
        env = dict(os.environ, ERP_SMOKE_BASE="http://127.0.0.1:%d" % self.server.server_port,
                   ERP_SMOKE_EXPECTED_SLOT=slot, ERP_EXPECT_EMPTY_SALES=str(allow_empty).lower())
        return subprocess.run(["sh", str(self.script), domain], env=env, capture_output=True, text=True)

    def test_only_preconnect_dns_failure_retries_login(self):
        root = self.script.parent
        wrapper = root / "curl"
        wrapper.write_text("""#!/bin/sh
set -eu
case "$*" in
    *"$MATCH"*)
        echo attempt >> "$COUNT"
        if [ "$(wc -l < "$COUNT")" -le "$FAILURES" ]; then exit "$FAIL_CODE"; fi ;;
esac
exec "$REAL_CURL" "$@"
""")
        wrapper.chmod(0o755)
        count = root / "count"
        for path in ("/api/auth/login", "/docs/item", "/api/v1/items"):
            for code, failures, attempts, result in ((6, 2, 3, 0), (6, 3, 3, 75), (28, 1, 1, 1)):
                with self.subTest(path=path, code=code, failures=failures):
                    count.write_text("")
                    with patch.dict(os.environ, PATH=str(root)+":"+os.environ["PATH"], REAL_CURL=shutil.which("curl"),
                                    MATCH=path, COUNT=str(count), FAIL_CODE=str(code), FAILURES=str(failures)):
                        response = self.check("erp-item")
                    self.assertEqual(response.returncode, result, response.stderr)
                    self.assertEqual(len(count.read_text().splitlines()), attempts)
                    self.assertNotIn("secret-", response.stderr + response.stdout)

    def test_dedicated_accounts_are_required(self):
        self.server.pending = True
        self.assertNotEqual(self.check("erp-auth").returncode, 0)
        self.server.pending = False
        for path in (self.profile, self.admin):
            credentials = path.read_text()
            path.unlink()
            self.assertNotEqual(self.check("erp-auth").returncode, 0)
            path.write_text(credentials)

    def test_page_contract(self):
        valid = page()
        cases = [
            ({"success": True, "error": None, "data": valid}, True),
            ({"success": False, "error": {"code": "FAILED"}, "data": valid}, False),
            ({"success": True, "error": {"code": "FAILED"}, "data": valid}, False),
            ({"success": True, "error": None, "data": {"content": None}}, False),
            ({"success": True, "data": valid}, False),
            ({"data": valid, "error": None}, False),
        ]
        for domain in ("item", "notification", "sales"):
            for response, accepted in cases:
                with self.subTest(domain=domain, response=response):
                    self.server.response = response
                    result = self.check("erp-" + domain, {ROUTES["sales"]: {"get": {}}})
                    self.assertEqual(result.returncode == 0, accepted, result.stderr)

    def test_auth_me_and_admin(self):
        result = self.check("erp-auth")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("SKIPPED", result.stdout)
        self.assertEqual(self.server.auth["/api/users/me"], "Bearer secret-tester")
        self.assertEqual(self.server.auth[ADMIN_PATH], "Bearer secret-test-admin")
        self.assertNotIn("secret-", result.stdout + result.stderr)

    def check_candidate(self, domain):
        self.server.candidate = domain
        root = self.script.parent
        docker = root / "docker"
        docker.write_text("""#!/bin/sh
set -eu
test "$1" = exec
shift
if [ "$1" = -i ]; then shift; fi
test "$1" = router
shift
exec "$@"
""")
        docker.chmod(0o755)
        address = "127.0.0.1:%d" % self.server.server_port
        env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                   ERP_SMOKE_BASE="http://127.0.0.1:1" if domain == "auth" else "http://" + address,
                   ERP_SMOKE_EXPECTED_SLOT="")
        return subprocess.run(
            ["sh", str(self.script), "erp-" + domain, "candidate", address, "router"],
            env=env, capture_output=True, text=True,
        )

    def test_auth_candidate_uses_direct_router_for_both_accounts(self):
        result = self.check_candidate("auth")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.server.calls, ["/api/users/me", ADMIN_PATH])
        self.assertEqual(self.server.auth[ADMIN_PATH], "Bearer secret-test-admin")

    def test_gateway_prefers_documented_public_routes(self):
        for domain, public in PUBLIC_ROUTES.items():
            self.server.paths[domain] = {ROUTES[domain]: {"get": {}}, public: {"get": {}}}
        result = self.check("api-gateway")
        self.assertEqual(result.returncode, 0, result.stderr)
        for domain, public in PUBLIC_ROUTES.items():
            self.assertEqual(self.server.auth[public + list_query(domain)], "Bearer secret-tester")
            self.assertNotIn(ROUTES[domain] + list_query(domain), self.server.calls)

    def test_failed_public_request_cannot_fall_back_to_legacy(self):
        for domain, public in PUBLIC_ROUTES.items():
            with self.subTest(domain=domain):
                self.server.calls.clear()
                self.server.paths[domain] = {ROUTES[domain]: {"get": {}}, public: {"get": {}}}
                self.server.status[public + list_query(domain)] = 404
                result = self.check("erp-" + domain)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.server.calls, [public + list_query(domain)])

    def test_public_probe_uses_only_documented_get_routes(self):
        for domain, public in PUBLIC_ROUTES.items():
            legacy = ROUTES[domain]
            for paths, expected in [
                ({public: {"get": {}}}, public),
                ({legacy: {"get": {}}}, legacy),
                ({public: {"post": {}}, legacy: {"get": {}}}, legacy),
                ({public: {"post": {}}, legacy: {"get": None}}, None),
                ({"/api/other": {"get": {}}}, None),
            ]:
                with self.subTest(domain=domain, paths=paths):
                    self.server.calls.clear()
                    self.server.paths[domain] = paths
                    result = self.check("erp-" + domain)
                    self.assertEqual(result.returncode == 0, expected is not None, result.stderr)
                    self.assertEqual(self.server.calls, [expected + list_query(domain)] if expected else [])

    def test_direct_domain_probe_requires_versioned_get(self):
        for domain, public in PUBLIC_ROUTES.items():
            with self.subTest(domain=domain):
                self.server.calls.clear()
                self.server.paths[domain] = {public: {"get": {}}}
                self.assertNotEqual(self.check_candidate(domain).returncode, 0)
                self.server.paths[domain][ROUTES[domain]] = {"get": {}}
                result = self.check_candidate(domain)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.server.calls, [ROUTES[domain] + list_query(domain)])

    def test_auth_mismatched_or_inactive_profile_fails(self):
        for invalid in (dict(USER, employeeNumber="other-user"), dict(USER, userStatus="SUSPENDED")):
            self.server.profile = invalid
            result = self.check("erp-auth")
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("other-user", result.stdout + result.stderr)
        self.server.profile = USER
        self.server.status["/api/users/me"] = 403
        self.assertNotEqual(self.check("erp-auth").returncode, 0)

    def test_configured_admin_errors_cannot_skip(self):
        self.admin.write_text("")
        self.assertNotEqual(self.check("erp-auth").returncode, 0)
        self.admin.write_text('{"employeeNumber":"test-admin"}')
        self.server.admin_role = "HQ_STAFF"
        self.assertNotEqual(self.check("erp-auth").returncode, 0)
        self.assertNotIn(ADMIN_PATH, self.server.calls)
        self.server.admin_role = "ADMIN"
        self.server.users = {"content": ["private-data"]}
        self.assertNotEqual(self.check("erp-auth").returncode, 0)
        self.server.status[ADMIN_PATH] = 500
        result = self.check("erp-auth")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("returned 500", result.stderr)
        for value in ("secret-", "private-data", "test-admin", "SKIPPED"):
            self.assertNotIn(value, result.stdout + result.stderr)

    def test_page_metadata_and_row_shape(self):
        for domain, row in (("item", {"id": 1, "sku": "A", "name": "part", "active": False}),
                            ("notification", {"id": 1, "type": "ORDER", "summary": "order", "createdAt": "time"})):
            valid = page([row])
            for data in (valid, dict(valid, page=True), dict(valid, totalPages=0), {"content": []},
                         dict(valid, content=[{"id": 1}]), dict(valid, content=[row, row])):
                with self.subTest(domain=domain, data=data):
                    self.server.response = {"success": True, "error": None, "data": data}
                    result = self.check("erp-" + domain)
                    self.assertEqual(result.returncode == 0, data is valid, result.stderr)

    def test_public_business_request_must_hit_expected_slot(self):
        for domain in ("auth", "item", "notification"):
            path = "/api/users/me" if domain == "auth" else ROUTES[domain] + "?size=1"
            header = "X-ERP-" + domain.title() + "-Slot"
            self.server.headers["/docs/" + domain] = [(header, "green")]
            self.server.headers[ADMIN_PATH] = [("X-ERP-Auth-Slot", "green")]
            self.server.headers[ROUTES["auth"]] = [("X-ERP-Auth-Slot", "green")]
            for values in ([], ["blue"], ["blue", "green"], ["green"]):
                with self.subTest(domain=domain, values=values):
                    self.server.headers[path] = [(header, value) for value in values]
                    result = self.check("erp-" + domain, slot="green")
                    self.assertEqual(result.returncode == 0, values == ["green"], result.stderr)

    def test_item_peer_requires_200_and_success(self):
        root = self.script.parent
        docker = root / "docker"
        docker.write_text(
            "#!/bin/sh\n"
            "for url do :; done\n"
            "case \"$url\" in\n"
            "  'http://item-blue:8082/api/v1/items?size=1') body=$BODY ;;\n"
            "  'http://item-blue:8082/api/v1/items?page=0&size=20') body=${WARM_BODY:?} ;;\n"
            "  *) exit 1 ;;\n"
            "esac\n"
            "cat > /dev/null\n"
            "printf '%s\\n%s' \"$body\" \"$STATUS\"\n"
        )
        docker.chmod(0o755)
        for mode in ("router", "caller"):
            for status, success, accepted in (("200", True, True), ("200", False, False),
                                              ("201", True, False), ("302", True, False)):
                with self.subTest(mode=mode, status=status, success=success):
                    env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ["PATH"],
                               ERP_SMOKE_BASE="http://127.0.0.1:%d" % self.server.server_port,
                               BODY=json.dumps({"data": page(), "success": success, "error": None}),
                               STATUS=status)
                    if mode == "router":
                        env["WARM_BODY"] = json.dumps({"data": dict(page(), size=20), "success": success, "error": None})
                    else:
                        env["WARM_BODY"] = ""
                    result = subprocess.run(
                        ["sh", str(self.script), "erp-item", "item-peer", "item-blue", mode, "other", "curl"],
                        env=env, capture_output=True, text=True,
                    )
                    self.assertEqual(result.returncode == 0, accepted, result.stderr)

    def test_gateway_checks_sales_list(self):
        result = self.check("api-gateway", {ROUTES["sales"]: {"get": {}}})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(ROUTES["sales"] + "?size=10", self.server.calls)

    def test_gateway_slot_checked_on_business_calls(self):
        paths = {ROUTES["sales"]: {"get": {}}}
        self.server.default_headers = [("x-erp-gateway-slot", "blue")]
        result = self.check("api-gateway", paths, slot="blue")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.server.headers["/api/users/me"] = [("X-ERP-Gateway-Slot", "green")]
        result = self.check("api-gateway", paths, slot="blue")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("path=/api/users/me", result.stderr)

    def test_wrong_document_slot_stops_before_login(self):
        self.server.default_headers = [("X-ERP-Gateway-Slot", "green")]
        for service, path, headers in (
                ("api-gateway", "/swagger-ui/index.html", self.server.default_headers * 2),
                ("api-gateway", "/docs/procurement", [("X-ERP-Gateway-Slot", "blue")]),
                ("erp-item", "/docs/item", [])):
            with self.subTest(path=path):
                self.server.headers = {path: headers}
                result = self.check(service, slot="green")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("path=" + path, result.stderr)
                self.assertEqual(self.server.logins, 0)

    def test_login_slot_failure_is_diagnosed_without_replaying_post(self):
        self.server.default_headers = [("X-ERP-Gateway-Slot", "green")]
        for values, actual in ((["blue"], "blue"), ([], "missing"), (["green", "green"], "duplicate"),
                               (["green", "blue"], "duplicate"), (["GREEN"], "invalid"),
                               (["secret-slot"], "invalid")):
            with self.subTest(values=values):
                request_id = "ab" * 16 if actual == "blue" else "secret-request"
                self.server.headers[ROUTES["auth"]] = [
                    ("X-Request-Id", request_id), ("Set-Cookie", "secret-cookie"),
                    *(("X-ERP-Gateway-Slot", value) for value in values),
                ]
                self.server.logins = 0
                result = self.check("api-gateway", slot="green")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.server.logins, 1)
                self.assertEqual(self.server.calls, [])
                for field in ("method=POST", "path=/api/auth/login", "expected=green", "actual=" + actual,
                              f"count={len(values)}", "requestId=" + (request_id if actual == "blue" else "-")):
                    self.assertIn(field, result.stderr)
                self.assertNotIn("secret-", result.stderr + result.stdout)

    def test_gateway_rejects_empty_even_with_bootstrap_flag(self):
        result = self.check("api-gateway", {}, allow_empty=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sales: no deployed API", result.stderr)

    def test_only_explicit_sales_bootstrap_accepts_empty(self):
        self.assertNotEqual(self.check("erp-sales", {}).returncode, 0)
        self.assertEqual(self.check("erp-sales", {}, allow_empty=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()
