"""Offline tests for external health probes, the KST stop window, and deployment boundaries."""
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile


def load(name):
    path = Path(__file__).resolve().parents[2] / "monitoring/aws" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


watch, setup = load("external-watch"), load("external-setup")
NOW = datetime(2026, 12, 16, 20, 45, tzinfo=watch.KST)
MIN = timedelta(minutes=1)
STOP = NOW.replace(hour=21, minute=0)
START = STOP + timedelta(hours=12)
ACCOUNT = "123456789012"
TOPIC = f"arn:aws:sns:ap-northeast-2:{ACCOUNT}:erp-dev-monitoring-alerts"
HOSTS = {"dev": "i-111", "jenkins": "i-222"}


class WatchTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, TOPIC=TOPIC, HOSTS=json.dumps(HOSTS))
        env.start()
        self.addCleanup(env.stop)
        self.services = {name: Mock() for name in ["ec2", "rds", "ssm", "sns", "cloudwatch"]}
        self.nodes = [dict(InstanceId=i, State=dict(Name="running"), LaunchTime=NOW-60*MIN) for i in HOSTS.values()]
        self.services["ec2"].describe_instances.return_value = dict(Reservations=[dict(Instances=self.nodes)])
        self.db = dict(DBInstanceStatus="available", LatestRestorableTime=NOW, BackupRetentionPeriod=3)
        self.rds = self.services["rds"]
        self.rds.describe_db_instances.return_value = dict(DBInstances=[self.db])
        self.rds.describe_db_snapshots.return_value = dict(DBSnapshots=[dict(Status="available", SnapshotCreateTime=NOW)])
        self.ssm = self.services["ssm"]
        self.ssm.exceptions.ParameterNotFound = FileNotFoundError
        self.ssm.get_parameter.side_effect = FileNotFoundError
        self.mail = self.services["sns"].publish
        self.metrics = self.services["cloudwatch"].put_metric_data

    def run_check(self, now, reason=None):
        with patch.object(watch, "probe", return_value=reason):
            return self.scan(now)

    def scan(self, now):
        self.logs = io.StringIO()
        with redirect_stdout(self.logs):
            result = watch.watch(self.services.get, now)
        self.ssm.get_parameter.side_effect = None
        self.ssm.get_parameter.return_value = dict(Parameter=self.ssm.put_parameter.call_args.kwargs)
        return result

    def subjects(self):
        return [call.kwargs["Subject"] for call in self.mail.call_args_list]

    def test_dev_stop_on_first_scan_and_overnight_alarms_survive_21h(self):
        self.nodes[0]["State"]["Name"] = "stopped"
        self.assertEqual(self.run_check(STOP-MIN)["dev"], "stopped")
        self.nodes[1]["State"]["Name"] = "stopping"
        self.run_check(STOP)
        self.nodes[1]["State"]["Name"] = "stopped"
        self.run_check(STOP+10*MIN)
        self.run_check(START-MIN)
        self.assertEqual(self.subjects(), ["[ERP 장애] 개발 EC2"])
        self.nodes[0].update(State=dict(Name="running"), LaunchTime=START)
        self.assertEqual(self.run_check(START)["dev"], "starting")
        self.assertEqual(self.run_check(START+5*MIN)["ERP"], "ok")
        self.assertEqual(self.subjects(), ["[ERP 장애] 개발 EC2", "[ERP 복구] 개발 EC2"])

    def test_normal_day_and_night_no_gap_in_public_monitoring(self):
        # Minute-by-minute simulation from before the scheduled stop through the next morning.
        for minute in range(-1, 731):
            now = STOP + minute*MIN
            if minute == 0:
                self.nodes[1]["State"]["Name"] = "stopping"
            if minute == 1:
                self.nodes[1]["State"]["Name"] = "stopped"
            if minute == 720:
                self.nodes[1].update(State=dict(Name="pending"), LaunchTime=START)
            if minute == 722:
                self.nodes[1]["State"]["Name"] = "running"
            self.db["LatestRestorableTime"] = now
            result = self.run_check(now)
            self.assertEqual((result["ERP"], result["Grafana"], result["backup"]), ("ok", "ok", "ok"))
            self.assertEqual(result["Jenkins"], "skipped" if 0 <= minute < 730 else "ok")
        self.mail.assert_not_called()

    def test_dev_stops_at_2110_and_jenkins_stays_stopped_after_0910(self):
        self.run_check(STOP-MIN)
        self.nodes[1]["State"]["Name"] = "stopped"
        self.run_check(STOP)
        self.nodes[0]["State"]["Name"] = "stopped"
        self.run_check(STOP+10*MIN)
        self.assertEqual(self.subjects(), ["[ERP 장애] 개발 EC2"])
        self.assertEqual(self.run_check(START+9*MIN)["jenkins"], "starting")
        self.assertEqual(self.subjects(), ["[ERP 장애] 개발 EC2"])
        self.assertEqual(self.run_check(START+10*MIN)["jenkins"], "stopped")
        self.run_check(START+11*MIN)
        self.assertEqual(self.subjects(), ["[ERP 장애] 개발 EC2", "[ERP 장애] Jenkins EC2"])
        self.nodes[1].update(State=dict(Name="running"), LaunchTime=START+12*MIN)
        self.assertEqual(self.run_check(START+12*MIN)["jenkins"], "starting")
        self.assertEqual(self.run_check(START+17*MIN)["Jenkins"], "ok")
        self.assertEqual(self.subjects()[-1], "[ERP 복구] Jenkins EC2")
        self.assertEqual(self.mail.call_count, 3)

    def test_early_jenkins_stop_is_not_reported_as_recovered_at_21h(self):
        self.nodes[1]["State"]["Name"] = "stopped"
        self.run_check(STOP-2*MIN)
        self.run_check(STOP-MIN)
        self.run_check(STOP)
        self.run_check(STOP+10*MIN)
        self.assertEqual(self.subjects(), ["[ERP 장애] Jenkins EC2"])

    def test_jenkins_overrun_across_midnight_and_late_stop(self):
        self.run_check(STOP+9*MIN)
        self.mail.assert_not_called()
        result = self.run_check((STOP+10*MIN).astimezone(timezone.utc))
        self.assertEqual((result["jenkins"], result["Jenkins"]), ("running", "skipped"))
        self.assertIn("21:10 (한국 시간)", self.mail.call_args.kwargs["Message"])
        self.run_check(STOP+180*MIN)
        self.assertEqual(self.subjects(), ["[ERP 장애] Jenkins EC2 예약 종료"])
        self.nodes[1]["State"]["Name"] = "stopped"
        self.run_check(STOP+181*MIN)
        self.run_check(STOP+182*MIN)
        self.assertEqual(self.subjects(), ["[ERP 장애] Jenkins EC2 예약 종료", "[ERP 복구] Jenkins EC2 예약 종료"])
        self.assertIn("중지됐습니다", self.mail.call_args.kwargs["Message"])

    def test_schedule_change_never_creates_a_false_jenkins_recovery(self):
        self.run_check(STOP-2*MIN, "DNS 오류")
        self.run_check(STOP-MIN, "DNS 오류")
        self.run_check(STOP)
        self.assertEqual(self.subjects()[3:], ["[ERP 복구] ERP HTTPS", "[ERP 복구] Grafana HTTPS"])
        self.run_check(STOP+10*MIN)
        self.assertEqual(self.subjects()[-1], "[ERP 장애] Jenkins EC2 예약 종료")
        self.run_check(START+10*MIN)
        self.assertEqual(self.mail.call_count, 6)

    def test_existing_v1_state_retains_dns_streak_and_backup_metadata(self):
        state = {"version": "erp-external-watch-v1", "last": int((STOP-MIN).timestamp()),
                 "armed": ["dev", "jenkins"], "cycle": "old", "failures": {"ERP HTTPS": 1, "Jenkins HTTPS": 2},
                 "backup_checked_at": int((STOP-2*MIN).timestamp())}
        self.ssm.get_parameter.side_effect = None
        self.ssm.get_parameter.return_value = dict(Parameter=dict(Value=json.dumps(state)))
        self.db["DBInstanceStatus"] = "stopped"
        self.run_check(STOP, "DNS 오류")
        self.assertEqual(self.subjects(), ["[ERP 장애] ERP HTTPS", "[ERP 장애] 개발 RDS"])
        saved = json.loads(self.ssm.put_parameter.call_args.kwargs["Value"])
        self.assertNotIn("armed", saved)
        self.assertNotIn("cycle", saved)
        self.assertNotIn("Jenkins HTTPS", saved["failures"])
        self.assertEqual(saved["backup_checked_at"], state["backup_checked_at"])

    def test_rds_stop_has_its_own_alert_without_an_invented_backup_result(self):
        self.nodes[1]["State"]["Name"] = "stopped"
        for i, status in enumerate(("stopping", "stopped", "starting")):
            self.db["DBInstanceStatus"] = status
            self.assertEqual(self.run_check(STOP+i*MIN)["backup"], "skipped-"+status)
            self.assertEqual(self.metrics.call_args.kwargs["MetricData"], [dict(MetricName="ExternalWatchCompleted", Value=1)])
        self.assertEqual(self.subjects(), ["[ERP 장애] 개발 RDS"])
        self.db.update(DBInstanceStatus="available", BackupRetentionPeriod=0)
        self.assertEqual(self.run_check(STOP+3*MIN)["backup"], "stale")
        self.assertEqual(self.metrics.call_args.kwargs["MetricData"][-1]["Value"], 1)
        self.run_check(STOP+4*MIN)
        self.assertEqual(self.subjects(), ["[ERP 장애] 개발 RDS", "[ERP 복구] 개발 RDS"])

    def test_two_consecutive_failures_single_recovery_and_no_duplicate_scan(self):
        self.assertEqual(self.run_check(NOW, "DNS 오류")["ERP"], "failed")
        self.assertEqual(self.run_check(NOW, "DNS 오류"), {"duplicate": True})
        self.ssm.put_parameter.assert_called_once()
        self.mail.assert_not_called()
        self.run_check(NOW+MIN, "TLS 오류")
        self.run_check(NOW+2*MIN, "HTTP 503")
        self.assertEqual(self.mail.call_count, 3)
        for call in self.mail.call_args_list:
            self.assertIn("TLS 오류", call.kwargs["Message"])
            self.assertNotIn("DNS 오류", call.kwargs["Message"])
        self.assertEqual(self.run_check(NOW+3*MIN)["ERP"], "ok")
        self.run_check(NOW+4*MIN)
        self.assertEqual(self.mail.call_count, 6)
        for call in self.mail.call_args_list[3:]:
            self.assertIn("복구", call.kwargs["Subject"])
            self.assertNotIn("최근 점검 결과", call.kwargs["Message"])
        self.assertTrue(all(c.kwargs["TopicArn"] == TOPIC for c in self.mail.call_args_list))

    def test_failure_mail_identifies_stage_without_exposing_exception_or_body(self):
        cases = [
            (socket.gaierror, 200, "DNS 조회"),
            (ssl.SSLCertVerificationError, 200, "TLS 인증서"),
            (ssl.SSLError, 200, "TLS 통신"),
            (ConnectionRefusedError, 200, "TCP 연결"),
            (TimeoutError, 200, "연결 시간"),
            (None, 503, "HTTP 503"),
            (None, 200, "HTTP 200"),
        ]
        for error, status, expected in cases:
            with self.subTest(expected), patch.object(watch.http.client, "HTTPSConnection") as conn:
                self.ssm.get_parameter.side_effect = FileNotFoundError
                self.mail.reset_mock()
                erp = Mock()
                healthy = Mock()
                healthy.getresponse.return_value.status = 200
                healthy.getresponse.return_value.read.return_value = b"Grafana Jenkins"
                conn.side_effect = lambda host, timeout: erp if host == "cog-erp.duckdns.org" else healthy
                erp.connect.side_effect = error("private-detail") if error else None
                response = erp.getresponse.return_value
                response.status = status
                response.read.return_value = b"private-detail"
                self.assertEqual(self.scan(NOW)["ERP"], "failed")
                self.mail.assert_not_called()
                self.scan(NOW+MIN)
                self.mail.assert_called_once()
                mail = self.mail.call_args.kwargs
                self.assertEqual(mail["Subject"], "[ERP 장애] ERP HTTPS")
                self.assertIn(expected, mail["Message"])
                self.assertNotIn("private-detail", str(mail))
                self.assertNotIn("private-detail", self.logs.getvalue())
                self.assertNotIn("private-detail", self.ssm.put_parameter.call_args.kwargs["Value"])
                self.assertEqual(erp.close.call_count, 2)
                self.run_check(NOW+2*MIN)
                self.assertEqual(self.mail.call_args.kwargs["Subject"], "[ERP 복구] ERP HTTPS")

    def test_https_status_and_service_marker_required(self):
        with patch.object(watch.http.client, "HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.read.return_value = b"Grafana"
            response.status = 302
            self.assertIn("HTTP 302", watch.probe("cog-monitor", "/login", b"grafana"))
            response.status = 200
            self.assertIn("HTTP 200", watch.probe("cog-jenkins", "/login", b"jenkins"))
            self.assertIsNone(watch.probe("cog-monitor", "/login", b"grafana"))
            conn.return_value.request.side_effect = TimeoutError
            self.assertIn("응답 시간", watch.probe("cog-monitor", "/login", b"grafana"))

    def test_one_day_retention_still_requires_snapshot_and_restore_point(self):
        self.db.update(BackupRetentionPeriod=1, LatestRestorableTime=None)
        self.assertEqual(self.run_check(NOW)["backup"], "stale")
        self.db["LatestRestorableTime"] = NOW
        self.assertEqual(self.run_check(NOW+MIN)["backup"], "ok")
        self.rds.describe_db_snapshots.return_value = dict(DBSnapshots=[])
        self.assertEqual(self.run_check(NOW+2*MIN)["backup"], "stale")

    def test_fresh_backup_clears_alarm_during_startup(self):
        self.db.update(DBInstanceStatus="stopped", BackupRetentionPeriod=1)
        self.run_check(NOW)
        self.db.update(DBInstanceStatus="available", LatestRestorableTime=None)
        self.assertEqual(self.run_check(NOW+MIN)["backup"], "starting")
        self.db["LatestRestorableTime"] = NOW+2*MIN
        self.assertEqual(self.run_check(NOW+2*MIN)["backup"], "ok")
        self.assertEqual(self.metrics.call_args.kwargs["MetricData"][-1]["Value"], 0)
        self.db["LatestRestorableTime"] = None
        self.assertEqual(self.run_check(NOW+3*MIN)["backup"], "stale")

    def test_backup_activation_grace_and_failure_without_ec2(self):
        self.nodes.clear()
        self.assertEqual(self.run_check(NOW-MIN)["backup"], "pending")
        self.assertEqual(self.run_check(NOW)["backup"], "ok")
        self.db["BackupRetentionPeriod"] = 0
        self.assertEqual(self.run_check(NOW+MIN)["backup"], "stale")
        sent = self.metrics.call_args.kwargs["MetricData"][-1]
        self.assertEqual((sent["MetricName"], sent["Value"]), ("BackupStale", 1))
        self.db.update(DBInstanceStatus="stopped", BackupRetentionPeriod=3, LatestRestorableTime=None)
        self.run_check(NOW+2*MIN)
        self.db["DBInstanceStatus"] = "available"
        self.assertEqual(self.run_check(NOW+3*MIN)["backup"], "starting")
        self.assertEqual(self.run_check(NOW+63*MIN)["backup"], "stale")
        self.db["LatestRestorableTime"] = NOW + 64*MIN
        self.rds.describe_db_snapshots.return_value = dict(DBSnapshots=[])
        self.assertEqual(self.run_check(NOW+64*MIN)["backup"], "stale")

    def test_scan_error_records_previous_success_and_cannot_publish_heartbeat(self):
        self.run_check(NOW)
        self.metrics.reset_mock()
        self.rds.describe_db_snapshots.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.run_check(NOW+MIN)
        self.metrics.assert_not_called()
        state = json.loads(self.ssm.put_parameter.call_args.kwargs["Value"])
        self.assertEqual(state["backup_checked_at"], int(NOW.timestamp()))
        self.assertEqual(state["last"], int((NOW+MIN).timestamp()))
        self.assertEqual(state["checks"]["backup"], "error")
        self.assertEqual(set(state["checks"]), {"dev", "ERP", "Grafana", "jenkins", "Jenkins", "backup"})

    def test_demo_sends_only_labelled_pair_without_touching_operational_state(self):
        sdk = Mock()
        sdk.client.side_effect = lambda name, config: self.services[name]
        with patch.dict(sys.modules, {"boto3": sdk, "botocore": Mock(), "botocore.config": Mock()}):
            self.assertEqual(watch.handler({"action": "test-email"}, None), {"demo": 2})
        self.assertEqual(self.mail.call_count, 2)
        for call, word in zip(self.mail.call_args_list, ["장애", "복구"]):
            self.assertIn("[훈련]", call.kwargs["Subject"])
            self.assertIn(word, call.kwargs["Subject"])
        self.ssm.put_parameter.assert_not_called()
        self.metrics.assert_not_called()


class SetupTest(unittest.TestCase):
    def test_fixed_package_and_least_privilege(self):
        with tempfile.TemporaryDirectory() as root:
            archive = Path(root) / "watch.zip"
            self.assertEqual(setup.package(archive), setup.package(archive))
            with zipfile.ZipFile(archive) as package:
                self.assertEqual(package.namelist(), ["handler.py"])
        permissions = setup.policy(ACCOUNT, TOPIC)["Statement"]
        self.assertEqual([p["Resource"] for p in permissions if p["Action"] == "sns:Publish"], [TOPIC])
        self.assertEqual({p["Action"] for p in permissions if p["Resource"] == "*"},
                         {"ec2:DescribeInstances", "cloudwatch:PutMetricData"})

    def test_preview_no_writes_and_owned_deployment(self):
        discovery = ACCOUNT, TOPIC, {"erp-dev": "i-111", "erp-jenkins": "i-222"}
        with tempfile.TemporaryDirectory() as temp, patch.object(setup, "discover", return_value=discovery), \
                patch.object(setup, "verify", return_value=(None, None, None, None)), \
                patch.object(setup, "aws", return_value={"FailedEntryCount": 0, "RuleArn": "rule"}) as aws, \
                redirect_stdout(io.StringIO()):
            setup.provision(Path(temp))
            aws.assert_not_called()
            setup.provision(Path(temp), apply=True)
            self.assertTrue(all(c.args[0] in {"events", "lambda", "logs", "iam"} for c in aws.call_args_list))
            target = json.loads(aws.call_args.args[-1])[0]
            self.assertEqual(json.loads(target["Input"]), {"action": "watch"})
            self.assertEqual(target["RetryPolicy"]["MaximumRetryAttempts"], 0)


if __name__ == "__main__":
    unittest.main()
