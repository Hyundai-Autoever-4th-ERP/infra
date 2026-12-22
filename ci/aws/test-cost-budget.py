#!/usr/bin/env python3
"""Exercise AWS Budgets ownership, notification and dry-run behavior without AWS access."""
from contextlib import redirect_stdout
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

script = Path(__file__).resolve().parents[2] / "monitoring/aws/cost-budget.py"
spec = importlib.util.spec_from_file_location("cost_budget", script)
cost = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cost)

ACCOUNT = "123456789012"
TOPIC = f"arn:aws:sns:ap-northeast-2:{ACCOUNT}:erp-dev-monitoring-alerts"
EMAIL = "recipient@example.invalid"
SUB = dict(Protocol="email", TopicArn=TOPIC, Owner=ACCOUNT, Endpoint=EMAIL,
           SubscriptionArn=TOPIC + ":12345678-1234-1234-1234-123456789abc")


class BudgetTest(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, ERP_BUDGET_EMAIL=EMAIL, AWS_PROFILE="workstation")
        env.start()
        self.addCleanup(env.stop)
        self.subscriptions = [SUB.copy()]
        self.existing = None
        self.writes = []
        self.actions = []
        self.output = io.StringIO()
        self.calls = []

    def aws(self, service, command, *args, payload=None):
        self.calls.append(command)
        self.assertNotIn(EMAIL, str(args))
        if command == "get-caller-identity":
            return {"Account": ACCOUNT}
        if command == "list-subscriptions-by-topic":
            self.assertEqual(args, ("--topic-arn", TOPIC))
            return {"Subscriptions": self.subscriptions}
        self.assertEqual(service, "budgets")
        if command == "create-budget":
            self.assertIsNone(self.existing)
            self.writes.append(payload)
            self.existing = copy.deepcopy(payload)
            return {}
        if command == "list-tags-for-resource":
            self.assertEqual(args, ("--resource-arn", f"arn:aws:budgets::{ACCOUNT}:budget/{cost.NAME}"))
            return dict(ResourceTags=self.existing["ResourceTags"])
        self.assertEqual(args[:4], ("--account-id", ACCOUNT, "--budget-name", cost.NAME))
        if command == "describe-budget":
            return {"Budget": self.existing["Budget"]} if self.existing else None
        if command == "describe-budget-actions-for-budget":
            return dict(Actions=self.actions)
        rows = self.existing["NotificationsWithSubscribers"]
        if command == "describe-notifications-for-budget":
            return dict(Notifications=[dict(row["Notification"], NotificationState="OK") for row in rows[::-1]])
        if command == "describe-subscribers-for-notification":
            spec = json.loads(args[-1])
            match, = [row for row in rows if row["Notification"] == spec]
            return dict(Subscribers=match["Subscribers"])
        self.fail("Unexpected AWS operation")

    def run_budget(self, apply=False):
        with patch.object(cost, "aws", side_effect=self.aws), redirect_stdout(self.output):
            cost.provision(apply)
        self.assertNotIn(EMAIL, self.output.getvalue())

    def test_preview_never_creates_and_apply_creates_once_then_checks(self):
        self.run_budget()
        self.assertFalse(self.writes)
        self.run_budget(True)
        self.existing["Budget"]["BudgetLimit"]["Amount"] = "80.000"
        self.run_budget(True)
        payload, = self.writes
        self.assertEqual(payload["AccountId"], ACCOUNT)
        budget = payload["Budget"]
        self.assertNotEqual(budget["BudgetName"], "My Zero-Spend Budget")
        self.assertEqual(budget["BudgetLimit"], {"Amount": "80", "Unit": "USD"})
        self.assertEqual((budget["BudgetType"], budget["TimeUnit"]), ("COST", "MONTHLY"))
        self.assertIs(budget["CostTypes"]["IncludeCredit"], False)
        self.assertNotIn("CostFilters", budget)
        self.assertTrue(payload["ResourceTags"])
        notices = payload["NotificationsWithSubscribers"]
        self.assertEqual([row["Notification"]["Threshold"] for row in notices], [80, 100])
        for row in notices:
            notice = row["Notification"]
            self.assertEqual((notice["NotificationType"], notice["ThresholdType"], notice["ComparisonOperator"]),
                             ("ACTUAL", "PERCENTAGE", "GREATER_THAN"))
            self.assertEqual(row["Subscribers"], [{"SubscriptionType": "EMAIL", "Address": EMAIL}])
        self.assertEqual(self.calls.count("describe-subscribers-for-notification"), 4)

    def test_default_percentage_omitted_in_list_requires_explicit_subscriber_lookup(self):
        self.run_budget(True)
        self.writes.clear()
        def omitted(service, command, *args, **kwargs):
            response = self.aws(service, command, *args, **kwargs)
            if command == "describe-notifications-for-budget":
                for row in response["Notifications"]:
                    row.pop("ThresholdType")
            return response

        with patch.object(cost, "aws", side_effect=omitted), redirect_stdout(self.output):
            cost.provision(True)
        self.assertFalse(self.writes)

    def test_foreign_or_drifted_resources_are_not_changed(self):
        self.run_budget(True)
        original = self.existing
        self.writes.clear()
        for change in (
            lambda x: x["ResourceTags"].clear(),
            lambda x: x["Budget"].update(CostFilters={"Service": ["Amazon EC2"]}),
            lambda x: x["Budget"]["CostTypes"].update(IncludeCredit=True),
            lambda x: x["Budget"]["BudgetLimit"].update(Amount="85"),
            lambda x: x["NotificationsWithSubscribers"].pop(),
            lambda x: x["NotificationsWithSubscribers"][0]["Notification"].update(ThresholdType="ABSOLUTE_VALUE"),
            lambda x: x["NotificationsWithSubscribers"][0]["Notification"].update(Threshold=100),
            lambda x: x["NotificationsWithSubscribers"][1]["Subscribers"].clear(),
            lambda x: self.actions.append({"ActionType": "APPLY_IAM_POLICY"}),
        ):
            self.existing = copy.deepcopy(original)
            change(self.existing)
            with self.assertRaises(SystemExit):
                self.run_budget(True)
            self.assertFalse(self.writes)

    def test_missing_pending_multiple_or_wrong_recipient_fails_closed(self):
        for records in ([], [SUB, SUB], [dict(SUB, Owner="111111111111")],
                        [dict(SUB, Endpoint="someone@example.invalid")], [dict(SUB, TopicArn=TOPIC + "-other")],
                        [dict(SUB, Protocol="email-json")], [dict(SUB, SubscriptionArn="PendingConfirmation")]):
            self.subscriptions = records
            with self.assertRaises(SystemExit) as error:
                self.run_budget(True)
            self.assertNotIn(EMAIL, str(error.exception))
        self.assertNotIn("describe-budget", self.calls)
        self.assertFalse(self.writes)

    def test_missing_approval_does_not_call_aws(self):
        with patch.dict(os.environ, ERP_BUDGET_EMAIL=""), self.assertRaises(SystemExit):
            self.run_budget(True)
        self.assertEqual(self.calls, [])

    def test_account_profile_and_private_reusable_payload(self):
        payload = {"Address": EMAIL}
        def read_twice(cmd, **kwargs):
            path = Path(cmd[-1].removeprefix("file://"))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(path.read_text()), payload)
            self.assertEqual(json.loads(path.read_text()), payload)
            return SimpleNamespace(returncode=0, stdout="")

        with patch.object(cost.subprocess, "run", side_effect=read_twice) as proc:
            cost.aws("budgets", "create-budget", payload=payload)
        args, opts = proc.call_args
        self.assertEqual(args[0][-2], "--cli-input-json")
        self.assertFalse(Path(args[0][-1].removeprefix("file://")).exists())
        self.assertIn("us-east-1", args[0])
        self.assertNotIn(EMAIL, str(args))
        self.assertEqual(opts["env"]["AWS_PROFILE"], "workstation")
        self.assertNotIn("ERP_BUDGET_EMAIL", opts["env"])

    def test_access_denied_and_incomplete_reads_are_not_treated_as_absent(self):
        for result in (SimpleNamespace(returncode=1, stderr="AccessDenied " + EMAIL),
                       SimpleNamespace(returncode=0, stdout='{"NextToken": "another page"}'),
                       SimpleNamespace(returncode=0, stdout="not JSON " + EMAIL)):
            with patch.object(cost.subprocess, "run", return_value=result), self.assertRaises(SystemExit) as error:
                cost.aws("budgets", "describe-budget")
            self.assertNotIn(EMAIL, str(error.exception))
        with patch.object(cost.subprocess, "run", return_value=SimpleNamespace(returncode=1, stderr="(NotFoundException)")):
            self.assertIsNone(cost.aws("budgets", "describe-budget"))
            with self.assertRaises(SystemExit):
                cost.aws("budgets", "describe-notifications-for-budget")


if __name__ == "__main__":
    unittest.main()
