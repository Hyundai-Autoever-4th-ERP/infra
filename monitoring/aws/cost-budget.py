#!/usr/bin/env python3
"""Plan an account-wide AWS budget. Only --apply can create the dedicated budget."""
import argparse
from decimal import Decimal, InvalidOperation
import json
import os
import re
import subprocess
import time
from tempfile import NamedTemporaryFile
from contextlib import nullcontext

REGION = "ap-northeast-2"
TOPIC = "erp-dev-monitoring-alerts"
NAME = "ERPDev-Monthly-PreCredit-USD80"
OWNER = {"Key": "ManagedBy", "Value": "ERPInfra-CostBudget"}
COST_TYPES = dict(IncludeCredit=False, IncludeTax=True, IncludeSubscription=True, UseBlended=False,
                  IncludeRefund=True, IncludeOtherSubscription=True, IncludeSupport=True,
                  IncludeUpfront=True, IncludeRecurring=True, IncludeDiscount=True, UseAmortized=False)
BUDGET = dict(BudgetName=NAME, BudgetLimit=dict(Amount="80", Unit="USD"),
              BudgetType="COST", TimeUnit="MONTHLY", CostTypes=COST_TYPES)
NOTICES = [dict(NotificationType="ACTUAL", ThresholdType="PERCENTAGE",
                ComparisonOperator="GREATER_THAN", Threshold=pct) for pct in (80, 100)]


def aws(service, command, *args, payload=None):
    region = "us-east-1" if service == "budgets" else REGION
    env = dict(os.environ, AWS_PAGER="", AWS_CLI_AUTO_PROMPT="off")
    env.pop("ERP_BUDGET_EMAIL", None)
    cmd = [env.get("AWS_CLI", "aws"), service, command, *args, "--region", region, "--output", "json"]
    try:
        # The CLI may parse the payload more than once. A pipe is not seekable.
        with (NamedTemporaryFile(mode="w", suffix=".json") if payload else nullcontext()) as tmp:
            if tmp:
                json.dump(payload, tmp)
                tmp.flush()
                cmd += ["--cli-input-json", "file://" + tmp.name]
            proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
        if proc.returncode:
            if command == "describe-budget" and "(NotFoundException)" in proc.stderr:
                return None
            raise SystemExit(f"AWS {service} {command} failed. Verify the profile and permissions.")
        result = json.loads(proc.stdout) if proc.stdout.strip() else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        raise SystemExit(f"AWS {service} {command} did not return a usable response.") from None
    if not isinstance(result, dict) or result.get("NextToken"):
        raise SystemExit(f"Unexpected or incomplete {command} result.")
    return result


def recipient():
    approved = os.environ.get("ERP_BUDGET_EMAIL", "")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", approved):
        raise SystemExit("Set ERP_BUDGET_EMAIL to the approved address before planning or applying.")
    account = aws("sts", "get-caller-identity").get("Account", "")
    if not re.fullmatch("[0-9]{12}", account):
        raise SystemExit("Invalid AWS account.")
    topic = f"arn:aws:sns:{REGION}:{account}:{TOPIC}"
    records = aws("sns", "list-subscriptions-by-topic", "--topic-arn", topic)["Subscriptions"]
    emails = [row for row in records if row["Protocol"] == "email"]
    if len(emails) != 1:
        raise SystemExit("Expected one confirmed ERP email subscription.")
    sub = emails[0]
    if (sub.get("TopicArn") != topic or sub.get("Owner") != account or sub.get("Endpoint") != approved
            or not re.fullmatch(re.escape(topic) + r":[a-fA-F0-9-]{36}", sub.get("SubscriptionArn", ""))):
        raise SystemExit("The ERP subscription is unconfirmed or does not match the approved recipient and account.")
    return account, dict(SubscriptionType="EMAIL", Address=sub["Endpoint"])


def verify(account, subscriber):
    args = ("--account-id", account, "--budget-name", NAME)
    result = aws("budgets", "describe-budget", *args)
    if result is None:
        return False
    arn = f"arn:aws:budgets::{account}:budget/{NAME}"
    tags = aws("budgets", "list-tags-for-resource", "--resource-arn", arn)
    if OWNER not in tags.get("ResourceTags", []):
        raise SystemExit("Existing budget is not managed by ERP. No update allowed.")
    budget = result["Budget"]
    limit = budget["BudgetLimit"]
    types = budget.get("CostTypes", {})
    if (any(budget.get(k) != BUDGET[k] for k in ("BudgetName", "BudgetType", "TimeUnit"))
            or limit["Unit"] != "USD" or Decimal(limit["Amount"]) != 80
            or types.get("IncludeCredit") is not False
            or any(types.get(key, default) != default for key, default in COST_TYPES.items())
            or any(budget.get(k) for k in ("CostFilters", "FilterExpression", "AutoAdjustData", "PlannedBudgetLimits"))
            or budget.get("BillingViewArn") not in (None, f"arn:aws:billing::{account}:billingview/primary")):
        raise SystemExit("Budget amount, scope or cost basis differs. Review the existing budget manually.")
    if aws("budgets", "describe-budget-actions-for-budget", *args).get("Actions") != []:
        raise SystemExit("Expected an alert-only budget with no actions.")
    notices = aws("budgets", "describe-notifications-for-budget", *args)["Notifications"]
    if len(notices) != len(NOTICES):
        raise SystemExit("Unexpected number of budget notifications.")
    for notice in NOTICES:
        # AWS sometimes omits the default ThresholdType. The subscriber lookup
        # below still has to match the explicit PERCENTAGE notification.
        if not any(all({"ThresholdType": "PERCENTAGE", **row}.get(k) == v
                       for k, v in notice.items()) for row in notices):
            raise SystemExit("Existing actual-spend thresholds differ.")
        recipients = aws("budgets", "describe-subscribers-for-notification",
                         *args, "--notification", json.dumps(notice))["Subscribers"]
        if recipients != [subscriber]:
            raise SystemExit("Unexpected budget subscriber.")
    return True


def provision(apply=False):
    account, subscriber = recipient()
    print(f"{NAME} · 계정 전체 월 80 USD · 크레딧 반영 전 실사용액 64/80 USD 초과 시 이메일 · 자동 조치 없음")
    if verify(account, subscriber):
        print("설정이 이미 일치합니다. 변경하지 않았습니다.")
        return
    if not apply:
        print("미리보기입니다. --apply를 지정하면 이 예산 한 개만 생성합니다.")
        return
    # Budget and subscriber configuration are submitted together. No update or deletion path.
    pairs = [dict(Notification=notice, Subscribers=[subscriber]) for notice in NOTICES]
    aws("budgets", "create-budget", payload=dict(AccountId=account, Budget=BUDGET, ResourceTags=[OWNER],
                                                NotificationsWithSubscribers=pairs))
    for delay in (0, 1, 2, 4):
        if delay:
            time.sleep(delay)
        if verify(account, subscriber):
            print("새 월 예산과 실제 사용액 알림 2개를 확인했습니다.")
            return
    raise SystemExit("Creation submitted but not confirmed. Run the read-only plan again.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="create the isolated ERP budget only when absent")
    try:
        provision(parser.parse_args().apply)
    except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError):
        raise SystemExit("Unexpected AWS response. Verify the existing configuration before retrying.") from None
