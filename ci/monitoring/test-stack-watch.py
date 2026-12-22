"""Exercise stack-watch with synthetic endpoint, CloudWatch and Docker responses."""
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import ssl
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "monitoring/collectors/stack-watch.py"
SPEC = importlib.util.spec_from_file_location("watch", SCRIPT)
watch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(watch)
NOW = 1797387448
CID = "f" * 64
NAME = "erp-dev-item-green-1"
ALLOY = """
loki_source_file_files_active_total{component_id="loki.source.file.events"} 1
loki_write_batch_retries_total{component_id="loki.write.local",tenant=""} 2
loki_write_dropped_entries_total{component_id="loki.write.local",reason="rate_limited"} 3
loki_write_dropped_entries_total{component_id="loki.write.local",reason="queue_is_full"} 1
loki_write_dropped_entries_total{component_id="loki.write.foreign",reason="other"} 42
"""
AM = """
alertmanager_config_last_reload_successful 1
alertmanager_notifications_failed_total{integration="sns",reason="clientError"} 3
alertmanager_notifications_failed_total{integration="sns",reason="serverError"} 2
alertmanager_notifications_failed_total{integration="email",reason="serverError"} 4
"""


def scan(age=3, warn=False):
    row = dict(kind="scan", service="collector", containers=7, errors=int(warn), level="WARN" if warn else "INFO")
    values = [[str((NOW-age)*10**9), json.dumps(row)]]
    return json.dumps(dict(status="success", data=dict(resultType="streams", result=[dict(values=values)])))


class StackTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "docker.json"
        self.output = self.root / "stack-watch.prom"
        replacements = patch.multiple(watch, STATE=self.state, OUTPUT=self.output)
        replacements.start()
        self.addCleanup(replacements.stop)

    def test_actual_scan_time_is_reported_even_when_loki_is_reachable(self):
        with patch.object(watch, "local", return_value=scan(240)) as local:
            self.assertEqual(watch.loki(NOW), dict(loki_last_scan_timestamp_seconds=NOW-240, loki_scan_ok=1))
            self.assertIn("query_range", local.call_args.args[1])
            local.return_value = scan(warn=True)
            self.assertEqual(watch.loki(NOW)["loki_scan_ok"], 0)
            local.return_value = '{"status":"success","data":{"resultType":"streams","result":[]}}'
            self.assertEqual(watch.loki(NOW), dict(loki_last_scan_timestamp_seconds=0, loki_scan_ok=0))
            local.return_value = scan(-1)
            with self.assertRaises(ValueError):
                watch.loki(NOW)

    def test_real_component_names_and_failed_reload(self):
        with patch.object(watch, "local", side_effect=["ok", ALLOY, "ok", AM]):
            self.assertEqual(watch.alloy(NOW), dict(alloy_dropped_entries_total=4, alloy_batch_retries_total=2))
            self.assertEqual(watch.alertmanager(NOW), dict(alertmanager_sns_failed_total=5))
        with patch.object(watch, "local", side_effect=["ok", AM.replace("successful 1", "successful 0")]):
            with self.assertRaises(ValueError):
                watch.alertmanager(NOW)
        with patch.object(watch, "local", side_effect=["ok", ALLOY.replace("} 1", "} 0")]):
            with self.assertRaises(ValueError):
                watch.alloy(NOW)

    def test_idle_sns_topic_is_distinct_from_incomplete_fetch(self):
        series = dict(Id="failed", Values=[], StatusCode="Complete")
        with patch.object(watch, "command") as command:
            command.side_effect = lambda *a, **kw: json.dumps(dict(MetricDataResults=[series]))
            self.assertEqual(watch.sns(NOW), dict(sns_delivery_failures_15m=0))
            args = command.call_args.args
            self.assertEqual(args[:3], ("aws", "cloudwatch", "get-metric-data"))
            query, = json.loads(args[args.index("--metric-data-queries")+1])
            self.assertEqual(query["MetricStat"]["Metric"]["MetricName"], "NumberOfNotificationsFailed")
            series["Values"] = [2, 0, 3]
            self.assertEqual(watch.sns(NOW), dict(sns_delivery_failures_15m=5))
            series["StatusCode"] = "PartialData"
            with self.assertRaises(ValueError):
                watch.sns(NOW)

    def docker(self, now, count, events="", cid=CID, started=NOW-1):
        iso = datetime.fromtimestamp(started, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
        responses = [f"{cid} {NAME}\n{'e'*64} SECRET\n", f"{cid} /{NAME} {count} {iso} running null", events]
        with patch.object(watch, "command", side_effect=responses) as command:
            result = watch.docker(now)
            self.assertEqual(command.call_args_list[1].args[-1], cid)
            self.assertNotIn("SECRET", str(result))
            return tuple(result[f'container_{what}_5m{{name="{NAME}"}}'] for what in ("restarts", "oom"))

    def test_no_realert_for_old_count_slot_replacement_or_replayed_oom(self):
        self.assertEqual(self.docker(NOW, 9, started=NOW-3500), (0, 0))
        oom = f"{NOW*10**9} {CID} {NAME}"
        self.assertEqual(self.docker(NOW+1, 11, oom), (2, 1))
        self.assertEqual(self.docker(NOW+2, 11, oom), (2, 1))
        self.assertEqual(self.docker(NOW+3, 0, cid="b"*64), (2, 1))
        self.assertEqual(self.docker(NOW+301, 0, cid="b"*64), (0, 0))

    def test_relay_running_stopped_removed_and_unreadable_poll(self):
        sales = "erp-relays-sales-1"
        stock = "erp-relays-inventory-1"
        other = "b" * 64
        stamp = datetime.fromtimestamp(NOW-60, timezone.utc).isoformat().replace("+00:00", "Z")
        logs = json.dumps([{"Output": "SECRET"}, {"Output": str(NOW-30) + "\n"}])
        responses = [f"{CID} {sales}\n{other} {stock}",
                     f"{CID} /{sales} 1 {stamp} running {logs}\n{other} /{stock} 0 {stamp} exited null",
                     f"{(NOW-20)*10**9} {CID} {sales}"]
        with patch.object(watch, "command", side_effect=responses):
            rows = watch.docker(NOW)
        self.assertEqual(rows['relay_running{service="sales"}'], 1)
        self.assertEqual(rows['relay_last_poll_timestamp_seconds{service="sales"}'], NOW-30)
        self.assertEqual(rows['container_oom_5m{name="erp-relays-sales-1"}'], 1)
        self.assertEqual(rows['container_restarts_5m{name="erp-relays-sales-1"}'], 1)
        for service in ("inventory", "procurement"):
            self.assertEqual(rows[f'relay_running{{service="{service}"}}'], 0)
            self.assertEqual(rows[f'relay_last_poll_timestamp_seconds{{service="{service}"}}'], 0)
        self.assertNotIn("SECRET", str(rows))
        for invalid in ("", "SECRET", "1.0", "-2", str(NOW+60)):
            self.assertEqual(watch.last_poll(json.dumps([{"Output": invalid}]), NOW), 0)

    def test_checked_tls_connection(self):
        with patch.object(watch.ssl, "create_default_context") as create, \
                patch.object(watch.socket, "create_connection") as connect:
            tls = create.return_value.wrap_socket.return_value.__enter__.return_value
            expiry = "Dec 15 20:10:00 2027 GMT"
            tls.getpeercert.return_value = {"notAfter":expiry}
            host = watch.DOMAINS[0]
            self.assertEqual(watch.expiry(host), ssl.cert_time_to_seconds(expiry))
            connect.assert_called_once_with((host, 443), timeout=3)
            self.assertEqual(create.return_value.wrap_socket.call_args.kwargs["server_hostname"], host)

    def test_one_failed_source_does_not_leave_stale_or_sensitive_data(self):
        self.output.write_text("OLD")
        with patch.object(watch, "local", side_effect=[scan(), OSError("SECRET"), "ok", AM]), \
                patch.object(watch, "command", side_effect=subprocess.TimeoutExpired("SECRET", 1)), \
                patch.object(watch, "expiry", side_effect=[NOW+1000,ssl.SSLError("SECRET"),NOW+2000]), \
                patch.object(watch.time, "time", return_value=NOW), patch("builtins.print") as log:
            watch.main()
        samples = self.output.read_text()
        self.assertNotIn("SECRET", samples+str(log.call_args_list))
        self.assertNotIn("OLD", samples)
        self.assertNotIn("erp_alloy_dropped", samples)
        self.assertIn('erp_stack_watch_ok{source="alloy"} 0', samples)
        self.assertIn('erp_stack_watch_ok{source="alertmanager"} 1', samples)
        self.assertIn('erp_stack_watch_ok{source="sns"} 0', samples)
        self.assertIn('erp_stack_watch_ok{source="docker"} 0', samples)
        self.assertIn('erp_tls_probe_success{domain="cog-monitor.duckdns.org"} 0', samples)
        self.assertIn(f"erp_stack_watch_timestamp_seconds {NOW}", samples)
        self.assertEqual(list(self.root.iterdir()), [self.output])


if __name__ == "__main__":
    unittest.main()
