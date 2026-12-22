"""Check the development alarm plan and mocked writes without touching AWS."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "monitoring/aws/aws-alarms.py"
SPEC = importlib.util.spec_from_file_location("alarms", SCRIPT)
alarms = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(alarms)
ACCOUNT = "123456789012"
TOPIC = f"arn:aws:sns:ap-northeast-2:{ACCOUNT}:erp-dev-monitoring-alerts"
HOSTS = {"erp-dev": "i-123", "erp-jenkins": "i-456"}


class AlarmTest(unittest.TestCase):
    def setUp(self):
        self.configs = alarms.alarms(HOSTS, 70)
        self.trust, self.grant, self.rules = alarms.delivery(ACCOUNT, TOPIC, self.configs)
        self.writes = []
        self.existing = {"MetricAlarms": []}

    def aws(self, service, command, *args, absent=None):
        reads = {
            "get-caller-identity": dict(Account=ACCOUNT),
            "get-topic-attributes": dict(Attributes=dict(TopicArn=TOPIC)),
            "describe-db-instances": dict(DBInstances=[dict(DBInstanceIdentifier=alarms.DB)]),
            "describe-instances": dict(Reservations=[dict(Instances=[
                dict(InstanceId=value, Tags=[dict(Key="Name", Value=name)]) for name, value in HOSTS.items()])]),
            "describe-alarms": self.existing, "get-role": None, "describe-rule": None,
        }
        if command in reads:
            return reads[command]
        self.writes.append((service, command, args))
        return dict(FailedEntryCount=0)

    def run_plan(self, apply):
        with patch.object(alarms, "aws", side_effect=self.aws), redirect_stdout(io.StringIO()):
            alarms.provision(70, apply)

    def test_five_minutes_except_backup_and_missing_data(self):
        self.assertEqual(len(self.configs), 10)
        for name, item in self.configs.items():
            missing = {"ERPDev-BackupStale": "ignore", "ERPDev-ExternalWatch": "breaching"}
            self.assertEqual(item["TreatMissingData"], missing.get(name, "notBreaching"))
            self.assertEqual(item["DatapointsToAlarm"], item["EvaluationPeriods"])
            duration = 60 if name == "ERPDev-BackupStale" else 300
            self.assertEqual(item["Period"] * item["EvaluationPeriods"], duration)
            if name == "ERPDev-ExternalWatch":
                self.assertEqual(item["Dimensions"], [])
            elif item["Namespace"] == "AWS/EC2":
                self.assertIn(item["Dimensions"][0]["Value"], HOSTS.values())
            else:
                self.assertEqual(item["Dimensions"], [dict(Name="DBInstanceIdentifier", Value=alarms.DB)])
        backup = self.configs["ERPDev-BackupStale"]
        self.assertEqual((backup["Namespace"], backup["MetricName"], backup["Statistic"], backup["Threshold"]),
                         ("ERP/Dev", "BackupStale", "Maximum", 1))
        self.assertEqual(self.configs["ERPDev-RDS-Memory"]["Threshold"], 80 * 1024**2)
        self.assertEqual(self.configs["ERPDev-RDS-Storage"]["Threshold"], 2 * 1024**3)
        self.assertEqual(alarms.alarms(HOSTS, 66)["ERPDev-RDS-Connections"]["Threshold"], 66)

    def test_only_our_alarm_arns_and_real_recovery_transitions_notify(self):
        expected = {f"arn:aws:cloudwatch:ap-northeast-2:{ACCOUNT}:alarm:{key}" for key in self.configs}
        for state, name in alarms.RULES.items():
            pattern, target = self.rules[name]
            self.assertEqual(set(pattern["resources"]), expected)
            self.assertEqual(pattern["account"], [ACCOUNT])
            self.assertEqual(pattern["detail"]["state"]["value"], [state])
            if state == "OK":
                self.assertEqual(pattern["detail"]["previousState"]["value"], ["ALARM"])
            self.assertEqual(target["Arn"], TOPIC)
            self.assertEqual(target["RoleArn"], f"arn:aws:iam::{ACCOUNT}:role/{alarms.ROLE}")
            message = json.loads(target["InputTransformer"]["InputTemplate"])
            self.assertIn("경보 해제" if state == "OK" else "장애", message)
        condition = self.trust["Statement"][0]["Condition"]
        self.assertEqual(condition["StringEquals"]["aws:SourceAccount"], ACCOUNT)
        self.assertEqual(set(condition["ArnEquals"]["aws:SourceArn"]),
                         {f"arn:aws:events:ap-northeast-2:{ACCOUNT}:rule/{name}" for name in self.rules})
        self.assertEqual(self.grant["Statement"], [dict(Effect="Allow", Action="sns:Publish", Resource=TOPIC)])

    def test_preview_no_writes_and_apply_never_changes_sns(self):
        self.run_plan(False)
        self.assertEqual(self.writes, [])
        self.run_plan(True)
        expected = ["create-role", "put-role-policy"] + ["put-rule", "put-targets"] * 2 + ["put-metric-alarm"] * 10
        self.assertEqual([command for _, command, _ in self.writes], expected)
        self.assertFalse(any(service == "sns" for service, _, _ in self.writes))
        self.assertEqual([json.loads(args[-1]) for _, _, args in self.writes[-10:]], list(self.configs.values()))

    def test_foreign_action_aborts_before_mutations(self):
        self.existing["MetricAlarms"].append(dict(self.configs["ERPDev-RDS-CPU"], OKActions=["someone-else"]))
        with self.assertRaisesRegex(SystemExit, "unmanaged alarm"):
            self.run_plan(True)
        self.assertEqual(self.writes, [])


if __name__ == "__main__":
    unittest.main()
