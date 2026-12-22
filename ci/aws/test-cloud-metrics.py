#!/usr/bin/env python3
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

source = Path(__file__).resolve().parents[2] / "monitoring"
spec = importlib.util.spec_from_file_location("metrics", source / "collectors/cloud-metrics.py")
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


class Collectors(unittest.TestCase):
    def test_stale_jenkins_data_and_unknown_jobs(self):
        summary = {"at": 500, "disk_used_pct": 55, "mem_avail_mib": 45,
                   "jobs": {"infra": {"ts": 400, "number": 1, "duration_s": 20, "success": 1},
                            'other"\n': {}}}
        self.assertEqual(len(list(metrics.jenkins(summary, 700))), 7)
        with self.assertRaises(ValueError):
            list(metrics.jenkins(summary, 800))

    def test_container_name_is_bounded(self):
        rows = "a" * 64 + " erp-dev-auth-blue-1\n" + "b" * 64 + " test\n"
        with patch.object(metrics.subprocess, "check_output", return_value=rows), \
                patch.object(Path, "read_text", side_effect=FileNotFoundError):
            line, = metrics.containers(500)
        self.assertIn('name="erp-dev-auth-blue-1"', line)
        self.assertIn('id="/system.slice/docker-', line)
        with self.assertRaises(ValueError):
            metrics.metric("bogus", float("nan"))

    def test_relay_container_ids_are_mapped_to_bounded_names(self):
        rows = "".join(key * 64 + " erp-relays-" + name + "-1\n" for key, name in
                       zip("abc", ("sales", "inventory", "procurement")))
        with patch.object(metrics.subprocess, "check_output", return_value=rows), \
                patch.object(Path, "read_text", side_effect=FileNotFoundError):
            labels = list(metrics.containers(500))
        self.assertEqual(len(labels), 3)
        for line in labels:
            self.assertIn('name="erp-relays-', line)
            self.assertIn('erp_container_info', line)

    def test_backup_state_is_never_green_when_not_checked(self):
        snapshot = dict(last=1000, checks={"backup":"pending"})
        self.assertIn("erp_rds_backup_status 1.0", list(metrics.external(snapshot, 1100)))
        self.assertFalse(any("backup_stale" in v for v in metrics.external(snapshot, 1100)))
        snapshot.update(backup_checked_at=999, checks={"backup":"ok","jenkins":"running"})
        for now, code in ((1100, 2), (1250, 0)):
            rows = list(metrics.external(snapshot, now))
            self.assertIn(f"erp_rds_backup_status {code}.0", rows)
            self.assertIn("erp_rds_backup_checked_timestamp_seconds 999.0", rows)
        snapshot["checks"]["backup"]="stale"
        self.assertIn("erp_rds_backup_stale 1.0", list(metrics.external(snapshot, 1050)))

    def test_dashboard_navigation(self):
        dashboards = [json.loads(f.read_text()) for f in (source / "dashboards").glob("*.json")]
        self.assertEqual(len(dashboards), 9)
        self.assertIn("erp-delivery", {d["uid"] for d in dashboards})
        paths = {"/d/" + d["uid"] for d in dashboards}
        for d in dashboards:
            self.assertEqual({link["url"] for link in d["links"]}, paths - {"/d/" + d["uid"]})
            self.assertEqual(d["annotations"]["list"][0]["datasource"]["uid"], "erp-prom")


if __name__ == "__main__":
    unittest.main()
