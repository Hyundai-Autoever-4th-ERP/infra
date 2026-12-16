#!/usr/bin/env python3
"""Preview, provision, or test the independent ERP watchdog. No instance start or stop permissions."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import runpy
import tempfile
import time
import zipfile

HERE = Path(__file__).resolve().parent
common = runpy.run_path(str(HERE / "aws-alarms.py"))
aws, discover, REGION, DB = (common[key] for key in ("aws", "discover", "REGION", "DB"))
NAME = "erp-dev-external-watch"
OWNER = "Managed by ERP infra monitoring/external-setup.py"
GROUP = "/aws/lambda/" + NAME
POLICY = "ERPExternalWatch"
SID = "ERPWatchSchedule"
TRUST = {"Version": "2012-10-17", "Statement": [
    {"Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}
]}


def policy(account, topic):
    db = f"arn:aws:rds:{REGION}:{account}:db:{DB}"
    snapshot = f"arn:aws:rds:{REGION}:{account}:snapshot:rds:{DB}-*"
    statements = [
        dict(Action="ec2:DescribeInstances", Resource="*"),
        dict(Action="rds:DescribeDBInstances", Resource=db),
        dict(Action="rds:DescribeDBSnapshots", Resource=[db, snapshot]),
        dict(Action=["ssm:GetParameter", "ssm:PutParameter"],
             Resource=f"arn:aws:ssm:{REGION}:{account}:parameter/erp/monitoring/external-watch"),
        dict(Action="cloudwatch:PutMetricData", Resource="*", Condition={"StringEquals": {"cloudwatch:namespace": "ERP/Dev"}}),
        dict(Action="sns:Publish", Resource=topic),
        dict(Action=["logs:CreateLogStream", "logs:PutLogEvents"],
             Resource=f"arn:aws:logs:{REGION}:{account}:log-group:{GROUP}:log-stream:*"),
    ]
    for entry in statements:
        entry["Effect"] = "Allow"
        entry.setdefault("Condition", {}).setdefault("StringEquals", {})["aws:RequestedRegion"] = REGION
    return {"Version": "2012-10-17", "Statement": statements}


def package(path):
    with zipfile.ZipFile(path, "w") as archive:
        item = zipfile.ZipInfo("handler.py")  # Stable timestamp for idempotent updates.
        item.external_attr = 0o100644 << 16
        archive.writestr(item, (HERE / "external-watch.py").read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    return base64.b64encode(hashlib.sha256(path.read_bytes()).digest()).decode()


def verify(account, config, target):
    role = aws("iam", "get-role", "--role-name", NAME, absent="NoSuchEntity")
    if role:
        info = role["Role"]
        if (info.get("Description") != OWNER or info["Arn"] != config["Role"]
                or info["AssumeRolePolicyDocument"] != TRUST
                or aws("iam", "list-attached-role-policies", "--role-name", NAME)["AttachedPolicies"]
                or set(aws("iam", "list-role-policies", "--role-name", NAME)["PolicyNames"]) - {POLICY}):
            raise SystemExit("Unexpected IAM role")
    fn = aws("lambda", "get-function-configuration", "--function-name", NAME, absent="ResourceNotFoundException")
    permission = None
    if fn:
        if fn.get("Description") != OWNER or fn["Role"] != config["Role"]:
            raise SystemExit("Unmanaged function")
        permission = aws("lambda", "get-policy", "--function-name", NAME, absent="ResourceNotFoundException")
        if permission:
            statements = json.loads(permission["Policy"])["Statement"]
            source = f"arn:aws:events:{REGION}:{account}:rule/{NAME}"
            if len(statements) != 1 or not (
                    statements[0]["Sid"] == SID and statements[0]["Principal"] == {"Service": "events.amazonaws.com"}
                    and statements[0]["Condition"]["ArnLike"]["AWS:SourceArn"] == source
                    and statements[0]["Condition"]["StringEquals"]["AWS:SourceAccount"] == account):
                raise SystemExit("Unexpected invocation permissions")
    rule = aws("events", "describe-rule", "--name", NAME, absent="ResourceNotFoundException")
    if rule:
        targets = aws("events", "list-targets-by-rule", "--rule", NAME)["Targets"]
        if (rule.get("Description") != OWNER or rule.get("EventPattern")
                or any(t["Id"] != target["Id"] or t["Arn"] != target["Arn"] for t in targets)):
            raise SystemExit("Unmanaged EventBridge rule")
    groups = aws("logs", "describe-log-groups", "--log-group-name-prefix", GROUP)["logGroups"]
    group = next((row for row in groups if row["logGroupName"] == GROUP), None)
    if group and not fn:
        raise SystemExit("Unmanaged log group")
    return role, fn, permission, group


def deploy_function(config, fn, path, digest):
    if not fn:
        for attempt in range(6):
            try:
                aws("lambda", "create-function", "--function-name", NAME, "--description", OWNER,
                    "--runtime", config["Runtime"], "--handler", config["Handler"], "--role", config["Role"],
                    "--environment", json.dumps(config["Environment"]), "--timeout", str(config["Timeout"]),
                    "--memory-size", str(config["MemorySize"]), "--zip-file", "fileb://" + str(path))
                break
            except SystemExit as error:
                # IAM trust may not yet have propagated to Lambda.
                if attempt == 5 or "cannot be assumed" not in str(error):
                    raise
                time.sleep(4)
        aws("lambda", "wait", "function-active-v2", "--function-name", NAME)
        return
    if any(fn.get(k) != v for k, v in config.items()):
        aws("lambda", "update-function-configuration", "--cli-input-json", json.dumps(config))
        aws("lambda", "wait", "function-updated-v2", "--function-name", NAME)
    if fn["CodeSha256"] != digest:
        aws("lambda", "update-function-code", "--function-name", NAME, "--zip-file", "fileb://" + str(path))
        aws("lambda", "wait", "function-updated-v2", "--function-name", NAME)


def provision(directory, apply=False, test_email=False):
    account, topic, hosts = discover()
    env = {"TOPIC": topic, "HOSTS": json.dumps({"dev": hosts["erp-dev"], "jenkins": hosts["erp-jenkins"]})}
    config = dict(FunctionName=NAME, Description=OWNER, Handler="handler.handler", Runtime="python3.13",
                  Role=f"arn:aws:iam::{account}:role/{NAME}", Environment=dict(Variables=env), Timeout=45, MemorySize=192)
    target = dict(Id="watch", Arn=f"arn:aws:lambda:{REGION}:{account}:function:{NAME}",
                  Input=json.dumps({"action": "watch"}), RetryPolicy=dict(MaximumRetryAttempts=0, MaximumEventAgeInSeconds=60))
    role, fn, permission, group = verify(account, config, target)
    archive = directory / "watch.zip"
    digest = package(archive)
    if test_email:
        if not fn or fn["CodeSha256"] != digest or fn["Environment"] != config["Environment"]:
            raise SystemExit("Apply the verified function first")
        os.environ["AWS_MAX_ATTEMPTS"] = "1"
        payload, response = directory / "test.json", directory / "response.json"
        payload.write_text(json.dumps({"action": "test-email"}))
        result = aws("lambda", "invoke", "--function-name", NAME, "--payload", "fileb://" + str(payload), str(response))
        if result.get("FunctionError") or json.loads(response.read_text()) != {"demo": 2}:
            raise SystemExit("Inspect the function logs before repeating the test")
        print("SNS accepted both drill messages. Confirm actual inbox delivery separately.")
        return
    print("Apply" if apply else "Preview only", NAME, REGION, topic, "every minute", "code", digest)
    if not apply:
        return
    if not role:
        aws("iam", "create-role", "--role-name", NAME, "--description", OWNER,
            "--assume-role-policy-document", json.dumps(TRUST))
    aws("iam", "put-role-policy", "--role-name", NAME, "--policy-name", POLICY,
        "--policy-document", json.dumps(policy(account, topic)))
    deploy_function(config, fn, archive, digest)
    if not group:
        aws("logs", "create-log-group", "--log-group-name", GROUP)
    if not group or group.get("retentionInDays") != 7:
        aws("logs", "put-retention-policy", "--log-group-name", GROUP, "--retention-in-days", "7")
    aws("lambda", "put-function-event-invoke-config", "--function-name", NAME,
        "--maximum-retry-attempts", "0", "--maximum-event-age-in-seconds", "60")
    rule = aws("events", "put-rule", "--name", NAME, "--description", OWNER,
               "--schedule-expression", "rate(1 minute)", "--state", "ENABLED")
    if not permission:
        aws("lambda", "add-permission", "--function-name", NAME, "--statement-id", SID,
            "--action", "lambda:InvokeFunction", "--principal", "events.amazonaws.com",
            "--source-arn", rule["RuleArn"], "--source-account", account)
    result = aws("events", "put-targets", "--rule", NAME, "--targets", json.dumps([target]))
    if result["FailedEntryCount"]:
        raise SystemExit(result["FailedEntries"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--apply", action="store_true")
    actions.add_argument("--test-email", action="store_true", help="Send one simulated alarm and recovery to the ERP topic")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        provision(Path(temp), args.apply, args.test_email)
