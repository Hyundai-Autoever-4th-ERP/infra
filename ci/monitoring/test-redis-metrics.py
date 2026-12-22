#!/usr/bin/env python3
"""Validate Redis INFO conversion without contacting a running development service."""
import contextlib
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[2] / "monitoring/collectors/redis-metrics.py"
spec = importlib.util.spec_from_file_location("redis_metrics", script)
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)

INFO = """# Clients
connected_clients:5
maxclients:10000
blocked_clients:1

# Memory
used_memory:100663296
maxmemory:134217728

# Stats
total_commands_processed:9876543
evicted_keys:0
rejected_connections:3
unexpected:private-response

# Errorstats
errorstat_ERR:count=1
""".replace("\n", "\r\n")


class RedisMetrics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target = Path(tmp.name) / "redis.prom"
        override = patch.object(metrics, "TARGET", self.target)
        override.start()
        self.addCleanup(override.stop)

    def test_single_info_request_no_secrets_in_arguments_or_environment(self):
        with patch.object(metrics.subprocess, "run") as run:
            run.return_value.stdout = INFO.encode()
            metrics.main()
        run.assert_called_once()
        args, options = run.call_args
        self.assertEqual(args[0], ["/usr/bin/docker", "exec", "erp-dev-redis-1", "redis-cli", "--raw",
                                   "INFO", "memory", "stats", "clients", "errorstats"])
        self.assertEqual(options["env"], {"PATH": "/usr/bin:/bin"})
        self.assertEqual(options["stderr"], subprocess.DEVNULL)
        self.assertEqual(self.target.stat().st_mode & 0o777, 0o644)
        out = self.target.read_text()
        self.assertNotIn("private-response", out)
        for key, value in (("connected_clients", 5), ("blocked_clients", 1), ("maxclients", 10000),
                           ("memory_used_percent", 75.0), ("scrape_success", 1), ("evicted_keys_total", 0),
                           ("oom_errors_total", 0), ("commands_processed_total", 9876543),
                           ("rejected_connections_total", 3)):
            self.assertIn(f"erp_redis_{key} {value}\n", out)

    def test_oom_does_not_require_eviction(self):
        out = metrics.measurements(INFO + "errorstat_OOM:count=7\r\n")
        self.assertIn("erp_redis_oom_errors_total 7\n", out)
        self.assertIn("erp_redis_evicted_keys_total 0\n", out)

    def test_unlimited_has_no_percent(self):
        out = metrics.measurements(INFO.replace("maxmemory:134217728", "maxmemory:0"))
        self.assertNotIn("memory_used_percent", out)
        self.assertIn("erp_redis_maxmemory_bytes 0\n", out)

    def test_partial_or_invalid_info_is_never_published(self):
        for raw in (INFO.replace("# Errorstats", ""), INFO.replace("maxclients:", "missing:"),
                    INFO.replace("blocked_clients:1", "blocked_clients:NaN"),
                    INFO + "used_memory:5\n", INFO + "errorstat_OOM:private-response\n"):
            with self.assertRaises(ValueError):
                metrics.measurements(raw)

    def test_no_stale_measurements_or_error_details_on_failure(self):
        for failure in (OSError("private-response"), subprocess.TimeoutExpired("docker", 8),
                        subprocess.CalledProcessError(1, "docker", stderr=b"private-response"), None):
            self.target.write_text("erp_redis_memory_used_percent 77\n")
            logs = io.StringIO()
            with patch.object(metrics, "read_info", side_effect=failure, return_value="NOAUTH private-response"), \
                    contextlib.redirect_stdout(logs), contextlib.redirect_stderr(logs):
                metrics.main()
            out = self.target.read_text()
            self.assertIn("erp_redis_scrape_success 0\n", out)
            self.assertIn("erp_redis_scrape_timestamp_seconds ", out)
            self.assertNotIn("memory_used_percent", out)
            self.assertNotIn("private-response", out + logs.getvalue())


if __name__ == "__main__":
    unittest.main()
