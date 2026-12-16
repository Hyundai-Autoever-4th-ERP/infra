#!/usr/bin/env python3
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

source = Path(__file__).resolve().parents[1] / "monitoring"
spec = importlib.util.spec_from_file_location("metrics", source / "cloud-metrics.py")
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

    def test_latest_recovery_point_and_completed_backup_required(self):
        db = dict(BackupRetentionPeriod=3, LatestRestorableTime="2026-12-16T12:00:00+00:00")
        now = metrics.epoch(db["LatestRestorableTime"])
        recent = [dict(SnapshotCreateTime="2026-12-16T10:50:00Z")]
        self.assertFalse(metrics.stale_backup(db, recent, now))
        self.assertTrue(metrics.stale_backup(db, recent, now + 3601))
        self.assertTrue(metrics.stale_backup(db, [], now))
        self.assertTrue(metrics.stale_backup(db, [dict(SnapshotCreateTime="2026-12-14T01:00:00Z")], now))
        self.assertTrue(metrics.stale_backup(dict(BackupRetentionPeriod=0), recent, now))

    def test_dashboard_navigation(self):
        dashboards = [json.loads(f.read_text()) for f in (source / "dashboards").glob("*.json")]
        self.assertEqual(len(dashboards), 8)
        paths = {"/d/" + d["uid"] for d in dashboards}
        for d in dashboards:
            self.assertEqual({link["url"] for link in d["links"]}, paths - {"/d/" + d["uid"]})
            self.assertEqual(d["annotations"]["list"][0]["datasource"]["uid"], "erp-prom")


if __name__ == "__main__":
    unittest.main()
