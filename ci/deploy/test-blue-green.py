"""Run the production slot switch with Nginx, Gateway, Item and five isolated HTTP fixture applications.

BG_TEST_GATEWAY and BG_TEST_ITEM must be locally available images of the two applications.
"""
import base64
import concurrent.futures
import hashlib
import hmac
import importlib.util
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import call, patch

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "deploy"))
SPEC = importlib.util.spec_from_file_location("bluegreen", REPO / "deploy/blue-green.py")
bg = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bg)
NGINX = "nginx@sha256:839a46320b970364a4b36235bc6460ebd59ef390e04aee23c55ade270301fc5c"


def test_header(key):
    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=")
    payload = dict(sub="pilot-test", role="HQ_STAFF", tokenType="ACCESS", exp=int(time.time()) + 600)
    message = b".".join(encode(json.dumps(v).encode()) for v in (dict(alg="HS256"), payload))
    return "Bearer " + (message + b"." + encode(hmac.digest(key.encode(), message, hashlib.sha256))).decode()


FIXTURE_PORTS = {"auth": 8081, "inventory": 8083, "procurement": 8084, "sales": 8085, "notification": 8086}


class RecoveryTest(unittest.TestCase):
    def test_public_dns_has_a_bounded_retry_and_does_not_skip_slot_check(self):
        failure = subprocess.CalledProcessError(6, "curl")
        good = "X-ERP-Item-Slot: green\n\n200"
        with patch.object(bg, "time"), patch.object(bg, "run", side_effect=[
                failure, "X-ERP-Item-Slot: blue\n\n200", failure, good, good, good]) as run:
            bg.wait_for_public_slot("http://test", "X-ERP-Item-Slot", "green")
            self.assertEqual(run.call_count, 6)
        with patch.object(bg, "time"), patch.object(bg, "run", side_effect=failure) as run:
            with self.assertRaises(bg.PublicDNSUnavailable):
                bg.wait_for_public_slot("http://test", "X-ERP-Item-Slot", "green")
            self.assertEqual(run.call_count, 3)
        with patch.object(bg, "wait_for_public_slot"), patch.object(
                bg, "run", side_effect=subprocess.CalledProcessError(75, "check-dev-api.sh")):
            with self.assertRaises(bg.PublicDNSUnavailable):
                bg.probe("api-gateway", "green", True)

    def test_item_peer_login_dns_failure_keeps_public_check_inconclusive(self):
        with patch.object(bg, "wait_for_public_slot"), patch.object(bg, "container"), patch.object(
                bg, "active", return_value="blue"), patch.object(bg, "run", side_effect=[
                    None, "image", subprocess.CalledProcessError(75, "check-dev-api.sh")]) as run:
            with self.assertRaises(bg.PublicDNSUnavailable):
                bg.probe("erp-item", "green", True)
            self.assertEqual(run.call_args.args[2], "item-peer")

    def test_post_switch_dns_retry_requires_same_image_and_new_public_proof(self):
        for service in ("erp-notification", "api-gateway"):
            with self.subTest(service=service), tempfile.TemporaryDirectory() as root, \
                    patch.object(bg, "JOURNAL", Path(root) / "transition"), \
                    patch.object(bg, "check_capacity"), patch.object(bg, "run"), \
                    patch.object(bg, "image_of", side_effect=["old", "ref@new", "other"]) as image, \
                    patch.object(bg, "active", return_value="blue") as active, \
                    patch.object(bg, "switch") as switch, patch.object(bg, "finish") as finish, \
                    patch.object(bg, "probe") as probe, patch.object(bg, "readiness"), patch.object(bg, "pin"):
                probe.side_effect = [None, None, bg.PublicDNSUnavailable()]
                with self.assertRaises(bg.PublicDNSUnavailable):
                    bg.release(service, "ref@new", "deploy", "token")
                tx = json.loads(bg.JOURNAL.read_text())
                self.assertEqual(tx["phase"], "checking")
                switch.assert_called_once_with(service, "green")
                with self.assertRaisesRegex(RuntimeError, "Stale|passed"):
                    bg.release(service, "ref@new", "verify", "token")
                active.return_value = "green"
                with self.assertRaisesRegex(RuntimeError, "differs"):
                    bg.release(service, "", "pending", "")
                image.side_effect = None
                image.return_value = "ref@new"
                probe.side_effect = bg.PublicDNSUnavailable()
                with self.assertRaises(bg.PublicDNSUnavailable):
                    bg.release(service, "", "pending", "")
                finish.assert_not_called()
                probe.side_effect = None
                bg.release(service, "", "pending", "")
                if service == "api-gateway":
                    self.assertEqual(json.loads(bg.JOURNAL.read_text())["phase"], "pending")
                    probe.side_effect = bg.PublicDNSUnavailable()
                    with self.assertRaises(bg.PublicDNSUnavailable):
                        bg.release(service, "", "pending", "")
                    finish.assert_not_called()
                else:
                    finish.assert_called_once_with(tx, True, already_switched=True)

    def test_public_slot_retries_only_transient_failures(self):
        ok = "X-ERP-Item-Slot: green\r\n\r\n200"
        for failure in (502, 503, 504):
            with self.subTest(status=failure), patch.object(bg, "time") as clock, patch.object(
                    bg, "run", side_effect=[f"X-ERP-Item-Slot: green\n\n{failure}", ok, ok, ok]) as run:
                bg.wait_for_public_slot("http://test/docs/item", "X-ERP-Item-Slot", "green")
                self.assertEqual(run.call_count, 4)
                self.assertEqual(clock.sleep.call_args_list, [call(1), call(0.25), call(0.25)])
        with patch.object(bg, "run", return_value="X-ERP-Item-Slot: green\n\n401") as run:
            with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
                bg.wait_for_public_slot("http://test/docs/item", "X-ERP-Item-Slot", "green")
            run.assert_called_once()

    def test_public_slot_needs_the_expected_header_after_connection_recovers(self):
        with patch.object(bg, "time"), patch.object(bg, "run", side_effect=[
                subprocess.CalledProcessError(7, "curl"), "X-ERP-Item-Slot: blue\n\n200",
            ] + ["X-ERP-Item-Slot: green\n\n200"] * 3) as run:
            bg.wait_for_public_slot("http://test/docs/item", "X-ERP-Item-Slot", "green")
            self.assertEqual(run.call_count, 5)

    def test_reload_settles_before_any_probe(self):
        for service in bg.PREFIX:
            with self.subTest(service=service), patch.object(bg, "write"), patch.object(bg, "run") as run, \
                    patch.object(bg.time, "sleep") as sleep:
                sleep.side_effect = lambda _: self.assertIn("reload", run.call_args.args)
                bg.switch(service, "green")
                sleep.assert_called_once_with(0.25)

    def test_a_late_old_worker_resets_the_streak_before_login(self):
        green = "X-ERP-Gateway-Slot: green\n\n200"
        blue = "X-ERP-Gateway-Slot: blue\n\n200"
        with patch.object(bg, "time") as clock, patch.object(bg, "run", side_effect=[
                green, green, blue, green, green, green, None]) as run:
            bg.probe("api-gateway", "green", True)
            self.assertEqual(run.call_count, 7)
            for request in run.call_args_list[:-1]:
                self.assertEqual(request.args[0], "curl")
                self.assertTrue(request.args[-1].endswith("/swagger-ui/index.html"))
            self.assertEqual(run.call_args.args, ("./check-dev-api.sh", "api-gateway"))
            self.assertEqual(run.call_args.kwargs["env"]["ERP_SMOKE_EXPECTED_SLOT"], "green")
            self.assertEqual(clock.sleep.call_args_list, [call(0.25), call(0.25), call(1), call(0.25), call(0.25)])

    def test_transient_errors_interrupt_a_good_streak(self):
        ok = "X-ERP-Sales-Slot: blue\n\n200"
        for error in ("HTTP/2 503\n\n503", subprocess.CalledProcessError(6, "curl"),
                      subprocess.CalledProcessError(28, "curl")):
            with self.subTest(error=error), patch.object(bg, "time"), patch.object(
                    bg, "run", side_effect=[ok, ok, error, ok, ok, ok]) as run:
                bg.wait_for_public_slot("https://test/docs/sales", "X-ERP-Sales-Slot", "blue")
                self.assertEqual(run.call_count, 6)

    def test_two_matches_at_the_deadline_do_not_allow_business_requests(self):
        bad = "X-ERP-Item-Slot: blue\n\n200"
        good = "X-ERP-Item-Slot: green\n\n200"
        with patch.object(bg, "time"), patch.object(bg, "run", side_effect=[bad] * 13 + [good] * 2) as run:
            with self.assertRaisesRegex(RuntimeError, "consecutive=2/3"):
                bg.probe("erp-item", "green", True)
            self.assertEqual(run.call_count, 15)

    def test_public_check_uses_only_the_final_header_block(self):
        first = "HTTP/1.1 100 Continue\r\nX-ERP-Item-Slot: blue\r\n\r\n"
        good = first + "HTTP/2 200\r\nx-Erp-ITEM-slot:\tgreen \r\nX-ERP-Gateway-Slot: blue\r\n\r\n200"
        with patch.object(bg, "time"), patch.object(bg, "run", return_value=good) as run:
            bg.wait_for_public_slot("https://test/docs/item", "X-ERP-Item-Slot", "green")
            self.assertEqual(run.call_count, 3)
        for values, actual in (([], "missing"), (["green", "blue"], "duplicate"),
                               (["green", "green"], "duplicate"), (["green, blue"], "invalid"),
                               (["green\r\n secret"], "invalid"), (["GREEN"], "invalid")):
            headers = first + "HTTP/2 200\r\nSet-Cookie: secret\r\nX-Request-Id: " + "af" * 16 + "\r\n"
            headers += "".join("X-ERP-Item-Slot: " + value + "\r\n" for value in values)
            with self.subTest(values=values), patch.object(bg, "run", return_value=headers + "\r\n200") as run:
                with self.assertRaises(RuntimeError) as caught:
                    bg.wait_for_public_slot("https://test/docs/item?secret", "X-ERP-Item-Slot", "green")
                message = str(caught.exception)
                for field in ("method=GET", "path=/docs/item", "actual=" + actual,
                              "count=" + str(len(values)), "requestId=" + "af" * 16):
                    self.assertIn(field, message)
                self.assertNotIn("secret", message)
                run.assert_called_once()

    def test_initial_readiness_precedes_public_checks_for_all_services(self):
        with patch.object(bg, "readiness") as ready, patch.object(bg, "probe") as probe, \
                patch.object(bg.time, "sleep") as sleep, patch.dict(os.environ, ERP_EXPECT_EMPTY_SALES="true"):
            probe.side_effect = lambda *_: self.assertEqual(ready.call_count, 7)
            bg.check_initial_slots()
            sleep.assert_called_once_with(0.25)
            self.assertEqual(ready.call_args_list, [call(s, "blue") for s in bg.PREFIX])
            self.assertEqual(probe.call_args_list, [call(s, "blue", True, s == "erp-sales") for s in bg.PREFIX])
            probe.reset_mock()
            probe.side_effect = subprocess.CalledProcessError(1, "check-dev-api.sh")
            with self.assertRaises(subprocess.CalledProcessError):
                bg.check_initial_slots()
            probe.assert_called_once()

    def test_interruption_and_stale_receipts(self):
        with tempfile.TemporaryDirectory() as root, patch.object(bg, "JOURNAL", Path(root) / "transition"):
            tx = dict(service="api-gateway", image="registry/app@sha256:example", token="current",
                      new="green", old="blue", phase="preparing")
            with patch.object(bg, "finish") as finish, patch.object(bg, "probe") as probe:
                for phase, accept in [("preparing", False), ("restoring", False), ("accepting", True)]:
                    tx["phase"] = phase
                    bg.write(bg.JOURNAL, json.dumps(tx))
                    bg.release("api-gateway", "", "pending", "")
                    finish.assert_called_with(tx, accept)
                tx["phase"] = "pending"
                bg.write(bg.JOURNAL, json.dumps(tx))
                with self.assertRaisesRegex(RuntimeError, "Stale"):
                    bg.release("api-gateway", tx["image"], "rollback", "previous")
                with self.assertRaisesRegex(RuntimeError, "Another service"):
                    bg.release("erp-item", "", "pending", "")
                probe.side_effect = RuntimeError("unhealthy")
                bg.release("api-gateway", "", "pending", "")
                finish.assert_called_with(tx, False)

    def test_domain_acceptance_rechecks_without_second_reload(self):
        with tempfile.TemporaryDirectory() as root, \
                patch.object(bg, "JOURNAL", Path(root) / "transition"), \
                patch.object(bg, "check_capacity"), patch.object(bg, "run", return_value=""), \
                patch.object(bg, "image_of", side_effect=lambda name: "old" if "blue" in name else "new"), \
                patch.object(bg, "active", return_value="blue"), patch.object(bg, "switch") as switch, \
                patch.object(bg, "probe") as probe, patch.object(bg, "readiness"), patch.object(bg, "pin"):
            svc = "erp-inventory"
            bg.release(svc, "new", "deploy", "test")
            switch.assert_called_once_with(svc, "green")
            self.assertEqual(probe.call_args_list, [
                call(svc, "blue", True, False), call(svc, "green", False, False),
                call(svc, "green", True, False), call(svc, "green", True, False),
            ])
            self.assertFalse(bg.JOURNAL.exists())

            switch.reset_mock()
            probe.side_effect = [None, None, None, RuntimeError("final probe")]
            with self.assertRaisesRegex(RuntimeError, "final probe"):
                bg.release(svc, "new", "deploy", "test")
            self.assertEqual(json.loads(bg.JOURNAL.read_text())["phase"], "accepting")
            probe.side_effect = None
            bg.release(svc, "", "pending", "none")
            self.assertEqual(switch.call_args_list, [call(svc, "green"), call(svc, "green")])
            self.assertFalse(bg.JOURNAL.exists())

    def test_item_recovery_unblocks_notification(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            with patch.object(bg, "JOURNAL", root / "transition"), patch.object(bg, "PINS", root / "pins"), \
                    patch.object(bg, "check_capacity"), patch.object(bg, "run", return_value=""), \
                    patch.object(bg, "image_of", side_effect=lambda name: "old" if "blue" in name else "new"), \
                    patch.object(bg, "active", return_value="blue"), patch.object(bg, "switch") as switch, \
                    patch.object(bg, "probe"), patch.object(bg, "readiness"), patch.object(bg, "pin"):
                for phase in ("preparing", "restoring", "accepting"):
                    tx = dict(service="erp-item", old="blue", new="green", image="new", previous="old",
                              phase=phase, token="none")
                    bg.write(bg.JOURNAL, json.dumps(tx))
                    with self.assertRaisesRegex(RuntimeError, "Another service"):
                        bg.release("erp-notification", "", "pending", "none")
                    self.assertEqual(json.loads(bg.JOURNAL.read_text()), tx)
                    bg.release("erp-item", "", "pending", "none")
                    switch.assert_called_with("erp-item", "green" if phase == "accepting" else "blue")
                    self.assertFalse(bg.JOURNAL.exists())
                    bg.release("erp-notification", "new", "deploy", "none")
                    switch.assert_called_with("erp-notification", "green")
                    self.assertFalse(bg.JOURNAL.exists())

    def test_sales_acceptance_follows_live_api_contract(self):
        for paths, expected in (({}, True), ({"/api/v1/sales-orders": {"get": {}}}, False)):
            with self.subTest(paths=paths), patch.object(bg, "run", return_value=json.dumps(
                    {"openapi": "3.0.1", "paths": paths})):
                self.assertEqual(bg.sales_has_empty_spec("green"), expected)
        with patch.object(bg, "run", return_value='{"paths":{}}'), self.assertRaisesRegex(RuntimeError, "OpenAPI"):
            bg.sales_has_empty_spec("green")

    def test_capacity_rejection_never_starts_a_slot(self):
        with tempfile.TemporaryDirectory() as root, patch.object(bg, "JOURNAL", Path(root) / "transition"), \
                patch.object(bg, "check_capacity", side_effect=RuntimeError("memory")), patch.object(bg, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "memory"):
                bg.release("erp-item", "candidate", "deploy", "next")
            run.assert_not_called()


@unittest.skipUnless(os.getenv("BG_TEST_GATEWAY") and os.getenv("BG_TEST_ITEM"), "requires local application images")
class SlotTest(unittest.TestCase):
    def test_cutover(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        previous = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, previous)
        for name in ["compose.dev.yaml", "compose.blue-green.yaml"]:
            shutil.copy(REPO / name, name)
        for name in ["deployed.env", "blue-green/slots.env"]:
            Path(name).parent.mkdir(exist_ok=True)
            Path(name).touch()
        key = secrets.token_hex(16)
        token = test_header(key)
        settings = dict(JWT_SECRET=key, AUTH_REDIS_PASSWORD=secrets.token_hex(32),
                        GATEWAY_REDIS_PASSWORD=secrets.token_hex(32), GATEWAY_IMAGE=os.environ["BG_TEST_GATEWAY"],
                        ITEM_IMAGE=os.environ["BG_TEST_ITEM"], COMPOSE_PROJECT_NAME="erp-bg-" + secrets.token_hex(4))
        for domain in ["AUTH", "ITEM", "SALES", "INVENTORY", "PROCUREMENT", "NOTIFICATION"]:
            settings[domain + "_DB_URL"] = "jdbc:postgresql://db:5432/item"
            settings[domain + "_DB_PASSWORD"] = "local-test"
        for domain in FIXTURE_PORTS:
            settings[domain.upper() + "_IMAGE"] = NGINX
        Path(".env").write_text("".join(f"{k}={v}\n" for k, v in settings.items()))
        Path("edge").mkdir()
        host_route = Path("edge/active.inc")
        Path("edge/default.conf").write_text(
            "server { listen 38080; location / { include /etc/nginx/conf.d/active.inc; } }\n")
        Path("fixture.yaml").write_text(f"""
services:
  gateway:
    ports: !override ["127.0.0.1::38080"]
  edge:
    image: {NGINX}
    network_mode: service:gateway
    volumes: ["./edge:/etc/nginx/conf.d:ro"]
  db:
    image: postgres:17
    environment: {{POSTGRES_USER: item_app, POSTGRES_PASSWORD: local-test, POSTGRES_DB: item}}
    networks: [item-backend]
    healthcheck: {{test: ["CMD-SHELL","pg_isready -U item_app"], interval: 1s, timeout: 3s, retries: 30}}
""")
        # A distinct response per slot detects a correct marker with an incorrect upstream.
        with Path("fixture.yaml").open("a") as overlay:
            for domain, port in FIXTURE_PORTS.items():
                for slot in ("blue", "green"):
                    name = f"{domain}-{slot}"
                    Path(name + ".conf").write_text(
                        f"server {{ listen {port}; default_type application/json; "
                        """location = /v3/api-docs { if (-f /tmp/reject-docs) { return 502; } return 200 '{"openapi":"3.0.1","paths":{}}'; } """
                        "location / { "
                        f"""return 200 '{{"status":"UP","fixture":"{name}","peer":"$remote_addr"}}'; }} }}\n""")
                    overlay.write(f"  {name}:\n    volumes: [./{name}.conf:/etc/nginx/conf.d/default.conf:ro]\n")
        compose = bg.COMPOSE + ["-f", "fixture.yaml"]
        runner = bg.run
        with patch.object(bg, "COMPOSE", compose), patch.object(bg, "HOST_ROUTE", host_route):
            def call(*args, **kwargs):
                if args[:2] == ("nginx", "-t"):
                    args = [*compose, "exec", "-T", "edge", "nginx", "-t"]
                elif args[:3] == ("systemctl", "reload", "nginx"):
                    args = [*compose, "exec", "-T", "edge", "nginx", "-s", "reload"]
                elif args[:2] == ("ps", "-C"):
                    args = [*compose, "exec", "-T", "edge", "ps", "-o", "args"]
                elif args[:2] == ("docker", "tag"):
                    tag = settings["COMPOSE_PROJECT_NAME"] + "/" + args[-1]
                    args = [*args[:-1], tag]
                    self.addCleanup(subprocess.run, ["docker", "image", "rm", tag], capture_output=True)
                return runner(*args, **kwargs)

            for svc in bg.PREFIX:
                bg.write(*bg.route(svc, "blue"))
            self.addCleanup(subprocess.run, [*compose, "--profile", "slots", "down", "-v"], check=True)
            call(*compose, "up", "-d", "--wait", "db", "redis", "gateway", "edge", "domain-router")
            call(*compose, "up", "-d", "--no-deps", *(bg.slot_name(s, "blue") for s in bg.PREFIX))
            addr = call(*compose, "port", "gateway", "38080", capture=True)
            # Keep a caller in the Sales network namespace throughout the switches.
            sales = bg.container("sales-blue")
            lookup = subprocess.run(["docker", "run", "--rm", "--network",
                                     settings["COMPOSE_PROJECT_NAME"] + "_default", "--entrypoint", "getent",
                                     NGINX, "hosts", "erp-item"], capture_output=True)
            self.assertEqual(lookup.returncode, 2, lookup.stderr)
            def direct(target="erp-item", source=sales):
                data = subprocess.check_output(
                    ["docker", "exec", "-i", source, "curl", "-fsS", "--max-time", "5", "-H", "@-",
                     "http://" + target + ":8082/api/v1/items?size=1"],
                    input="Authorization: " + token + "\n", text=True)
                self.assertIsInstance(json.loads(data)["data"]["content"], list)
            def external():
                req = urllib.request.Request("http://" + addr + "/api/v1/items?size=1",
                                             headers={"Authorization": token})
                with urllib.request.urlopen(req, timeout=6) as response:
                    self.assertIsInstance(json.load(response)["data"]["content"], list)
                    return response.headers["X-ERP-Gateway-Slot"], response.headers["X-ERP-Item-Slot"]

            def assert_fixture(domain, slot):
                with urllib.request.urlopen(f"http://{addr}/health/{domain}", timeout=5) as resp:
                    self.assertEqual(resp.headers[f"X-ERP-{domain.title()}-Slot"], slot)
                    self.assertEqual(json.load(resp)["fixture"], domain + "-" + slot)

            def assert_notification_peers(slot):
                # The fixture reports the TCP peer seen by the upstream, as the real app does.
                notification = "notification-" + slot
                for source, peer_name in (("gateway", "gateway"),
                                          ("procurement-" + slot, "erp-procurement"),
                                          ("inventory-" + slot, "erp-inventory"),
                                          ("sales-" + slot, "erp-sales")):
                    reply = call(*compose, "exec", "-T", source, "curl", "-fsS", "--max-time", "4",
                                 "http://erp-notification:8086/actuator/health", capture=True)
                    remote = json.loads(reply)["peer"]
                    dns = call(*compose, "exec", "-T", notification, "getent", "hosts", peer_name, capture=True)
                    self.assertEqual(remote, dns.split()[0], source)
                # Other domain slots do not have a Notification ingress or backend interface.
                for source in ("auth-" + slot,):
                    lookup = subprocess.run([*compose, "exec", "-T", source, "getent", "hosts",
                                             "erp-notification"], capture_output=True)
                    self.assertEqual(lookup.returncode, 2, source)

            with patch.object(bg, "run", side_effect=call), patch.object(bg, "check_capacity"):
                self.wait_until(lambda: call(*compose, "exec", "-T", "gateway", "curl", "-fsS",
                                            "http://127.0.0.1:8080/actuator/health", capture=True))
                self.wait_until(external)
                self.assertEqual(external(), ("blue", "blue"))
                direct()
                assert_notification_peers("blue")
                stop = threading.Event()
                def traffic(fn):
                    count = 0
                    while not stop.is_set():
                        fn()
                        count += 1
                        time.sleep(.05)
                    return count
                def probe(svc, slot, public, allow_empty_sales=False):
                    if svc.removeprefix("erp-") in FIXTURE_PORTS:
                        name = svc.removeprefix("erp-")
                        if public:
                            self.wait_until(lambda: assert_fixture(name, slot))
                        else:
                            reply = call(*compose, "exec", "-T", "domain-router", "curl", "-fsS",
                                         f"http://{bg.candidate_address(svc, slot)}/actuator/health", capture=True)
                            self.assertEqual(json.loads(reply)["fixture"], name + "-" + slot)
                        return
                    if public:
                        self.wait_until(lambda: self.assertEqual(external()[0 if svc == "api-gateway" else 1], slot))
                        direct()
                    elif svc == "erp-item":
                        direct("item-" + slot, bg.container("domain-router"))
                    else:
                        call(*compose, "exec", "-T", "gateway", "curl", "-fsS",
                             f"http://127.0.0.1:{bg.PORTS[slot]}/actuator/health", capture=True)
                original_ready = bg.readiness
                def ready(svc, slot):
                    if svc == "api-gateway":
                        self.wait_until(lambda: probe(svc, slot, False))
                    else:
                        original_ready(svc, slot)
                with concurrent.futures.ThreadPoolExecutor(2) as pool:
                    futures = [pool.submit(traffic, fn) for fn in (external, direct)]
                    try:
                        with patch.object(bg, "probe", side_effect=probe), patch.object(bg, "readiness", side_effect=ready):
                            for svc, keyname in (("api-gateway","GATEWAY_IMAGE"), ("erp-item","ITEM_IMAGE")):
                                image = settings[keyname]
                                bg.release(svc, image, "deploy", "pilot")
                                if svc == "api-gateway":
                                    self.assertEqual(external(), ("green","blue"))
                                    bg.release(svc, image, "rollback", "pilot")
                                    self.assertEqual(external(), ("blue","blue"))
                            self.assertEqual(external(), ("blue","green"))
                            # Reject the next Item candidate after switching and restore green.
                            def reject(svc, slot, public, allow_empty_sales=False):
                                probe(svc, slot, public)
                                if public and slot == "blue":
                                    raise RuntimeError("failed acceptance")
                            with patch.object(bg, "probe", side_effect=reject):
                                with self.assertRaisesRegex(RuntimeError, "failed acceptance"):
                                    bg.release("erp-item", settings["ITEM_IMAGE"], "deploy", "again")
                            self.assertEqual(external(), ("blue","green"))
                    finally:
                        stop.set()
                    print("Continuous successful requests (Gateway, Sales):", [f.result() for f in futures])

                expected = dict.fromkeys(FIXTURE_PORTS, "blue")
                with patch.object(bg, "probe", side_effect=probe):
                    for domain in expected:
                        self.wait_until(lambda d=domain: assert_fixture(d, "blue"))
                    for domain in expected:
                        with self.subTest(domain=domain):
                            bg.release("erp-" + domain, NGINX, "deploy", "integration")
                            expected[domain] = "green"
                            for name, slot in expected.items():
                                assert_fixture(name, slot)
                            self.assertEqual(external(), ("blue", "green"))
                # Exercise the production header check through the real edge and router.
                original_switch = bg.switch
                for transient in (False, True):
                    failures = []
                    candidate_requests = []
                    injected = False

                    def switch_with_fault(svc, slot):
                        nonlocal injected
                        if slot == "blue" and not injected:
                            injected = True
                            call(*compose, "exec", "-T", "sales-blue", "touch", "/tmp/reject-docs")
                        original_switch(svc, slot)

                    def sales_probe(svc, slot, public, allow_empty_sales=False):
                        def public_request(*args, **kwargs):
                            reply = call(*args, **kwargs)
                            if slot == "blue":
                                candidate_requests.append(reply)
                                if reply.endswith("502"):
                                    failures.append(502)
                                    if transient:
                                        call(*compose, "exec", "-T", "sales-blue", "rm", "-f", "/tmp/reject-docs")
                            return reply

                        if public:
                            with patch.object(bg, "run", side_effect=public_request):
                                bg.wait_for_public_slot(f"http://{addr}/docs/sales", "X-ERP-Sales-Slot", slot)
                        probe(svc, slot, public)

                    with patch.object(bg, "probe", side_effect=sales_probe), \
                            patch.object(bg, "switch", side_effect=switch_with_fault):
                        if transient:
                            bg.release("erp-sales", NGINX, "deploy", "retry-test")
                        else:
                            with self.assertRaisesRegex(RuntimeError, "HTTP 502"):
                                bg.release("erp-sales", NGINX, "deploy", "rollback-test")
                    if transient:
                        self.assertEqual(len(failures), 1)
                    else:
                        self.assertEqual(len(candidate_requests), 15)
                        self.assertTrue(candidate_requests[-1].endswith("502"))
                    self.assertFalse(bg.JOURNAL.exists())
                    expected["sales"] = "blue" if transient else "green"
                    for domain, slot in expected.items():
                        assert_fixture(domain, slot)
                    if not transient:
                        assert_notification_peers("green")
                    direct(source=bg.container("sales-" + expected["sales"]))

    @staticmethod
    def wait_until(fn):
        for _ in range(60):
            try:
                return fn()
            except (subprocess.CalledProcessError, OSError, AssertionError):
                time.sleep(1)
        return fn()


if __name__ == "__main__":
    unittest.main()
