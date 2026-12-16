#!/usr/bin/env python3
"""Install the monthly private RDS restore rehearsal and an independent cleanup-only trigger."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import time
import zipfile

HERE = Path(__file__).resolve().parent
common = runpy.run_path(str(HERE / "aws-alarms.py"))
aws, discover, REGION, SOURCE = (common[key] for key in ("aws", "discover", "REGION", "DB"))
NAME = "erp-dev-restore-drill"
OWNER = "Managed by ERP infra monitoring/restore-setup.py"
GROUP = "/aws/lambda/" + NAME
POLICY = "ERPMonthlyRestore"
DOCUMENT = "ERPDevCheckRestoredDb"
SCHEDULES = {"tick": "cron(0/5 * * * ? *)", "cleanup": "cron(2/15 * * * ? *)"}
TRUST = dict(Version="2012-10-17", Statement=[
    dict(Effect="Allow", Principal=dict(Service="lambda.amazonaws.com"), Action="sts:AssumeRole")
])


def policy(account, topic, dev, network):
    base = f"arn:aws:rds:{REGION}:{account}:"
    source = base + "db:" + SOURCE
    backup = base + "snapshot:rds:" + SOURCE + "-*"
    temp = base + "db:erp-dev-restore-20????"
    groups = [base + kind + ":" + network[key] for kind, key in
              (("subgrp", "DBSubnetGroupName"), ("pg", "DBParameterGroupName"), ("og", "OptionGroupName"))]
    state = f"arn:aws:ssm:{REGION}:{account}:parameter/erp/monitoring/restore-drill"
    rules = []

    def allow(actions, resources, **conditions):
        conditions.setdefault("StringEquals", {})["aws:RequestedRegion"] = REGION
        rules.append(dict(Effect="Allow", Action=actions, Resource=resources, Condition=conditions))

    allow("rds:DescribeDBInstances", [source, temp])
    allow("rds:DescribeDBSnapshots", [source, backup])
    allow("rds:ListTagsForResource", temp)
    allow("rds:RestoreDBInstanceFromDBSnapshot", [backup, *groups])
    allow("rds:RestoreDBInstanceFromDBSnapshot", temp,
          StringEquals={"aws:RequestTag/ManagedBy": "ERPDevRestoreDrill", "rds:DatabaseClass": "db.t4g.micro"},
          Bool={"rds:PubliclyAccessible": "false", "rds:MultiAz": "false"})
    allow("rds:AddTagsToResource", temp,
          StringEquals={"aws:RequestTag/ManagedBy": "ERPDevRestoreDrill"},
          StringLike={"aws:RequestTag/DrillMonth": "20????", "aws:RequestTag/DrillId": "?" * 32},
          **{"ForAllValues:StringEquals": {"aws:TagKeys": ["ManagedBy", "DrillMonth", "DrillId"]}})
    allow("rds:DeleteDBInstance", temp, StringEquals={"aws:ResourceTag/ManagedBy": "ERPDevRestoreDrill"},
          StringLike={"aws:ResourceTag/DrillMonth": "20????", "aws:ResourceTag/DrillId": "?" * 32})
    allow(["ssm:GetParameter", "ssm:PutParameter"], state)
    allow("ssm:PutParameter", state + "/claims/20????", StringEquals={"ssm:Overwrite": "false"})
    allow(["ssm:DescribeInstanceInformation", "ssm:GetCommandInvocation"], "*")
    allow("ssm:SendCommand", [f"arn:aws:ec2:{REGION}:{account}:instance/{dev}",
                              f"arn:aws:ssm:{REGION}:{account}:document/{DOCUMENT}"])
    allow("sns:Publish", topic)
    allow(["logs:CreateLogStream", "logs:PutLogEvents"], f"arn:aws:logs:{REGION}:{account}:log-group:{GROUP}:log-stream:*")
    return dict(Version="2012-10-17", Statement=rules)


def verify(role_arn, fn_arn):
    role = aws("iam", "get-role", "--role-name", NAME, absent="NoSuchEntity")
    if role:
        info = role["Role"]
        if (info.get("Description") != OWNER or info["Arn"] != role_arn or info["AssumeRolePolicyDocument"] != TRUST
                or aws("iam", "list-attached-role-policies", "--role-name", NAME)["AttachedPolicies"]
                or set(aws("iam", "list-role-policies", "--role-name", NAME)["PolicyNames"]) - {POLICY}):
            raise SystemExit("Unmanaged restore execution role")
    fn = aws("lambda", "get-function-configuration", "--function-name", NAME, absent="ResourceNotFoundException")
    grants = set()
    if fn:
        if fn.get("Description") != OWNER or fn["Role"] != role_arn:
            raise SystemExit("Unmanaged restore function")
        perms = aws("lambda", "get-policy", "--function-name", NAME, absent="ResourceNotFoundException")
        for stmt in json.loads(perms["Policy"])["Statement"] if perms else []:
            mode = stmt["Sid"]
            source = fn_arn.replace(":lambda:", ":events:").replace(":function:", ":rule/") + "-" + mode
            if (mode not in SCHEDULES or stmt["Principal"] != {"Service": "events.amazonaws.com"}
                    or stmt["Condition"]["ArnLike"]["AWS:SourceArn"] != source
                    or stmt["Condition"]["StringEquals"]["AWS:SourceAccount"] != fn_arn.split(":")[4]):
                raise SystemExit("Unexpected invocation policy")
            grants.add(mode)
    for mode in SCHEDULES:
        name = NAME + "-" + mode
        rule = aws("events", "describe-rule", "--name", name, absent="ResourceNotFoundException")
        if rule:
            targets = aws("events", "list-targets-by-rule", "--rule", name)["Targets"]
            if (rule.get("Description") != OWNER or rule.get("EventPattern")
                    or any(t["Id"] != mode or t["Arn"] != fn_arn for t in targets)):
                raise SystemExit("Unmanaged schedule or targets")
    groups = aws("logs", "describe-log-groups", "--log-group-name-prefix", GROUP)["logGroups"]
    group = next((r for r in groups if r["logGroupName"] == GROUP), None)
    if group and not fn:
        raise SystemExit("Unmanaged log group")
    return role, fn, grants, group


def deploy(work, role, env, fn):
    path = work / "restore.zip"
    with zipfile.ZipFile(path, "w") as archive:
        item = zipfile.ZipInfo("handler.py")
        item.external_attr = 0o100644 << 16
        archive.writestr(item, (HERE / "restore-drill.py").read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    digest = base64.b64encode(hashlib.sha256(path.read_bytes()).digest()).decode()
    args = ["--function-name", NAME, "--runtime", "python3.13", "--handler", "handler.handler",
            "--description", OWNER, "--timeout", "55", "--memory-size", "192", "--role", role,
            "--environment", json.dumps({"Variables": env})]
    if not fn:
        for attempt in range(6):
            try:
                aws("lambda", "create-function", *args, "--zip-file", "fileb://" + str(path))
                break
            except SystemExit as error:
                if attempt == 5 or "cannot be assumed" not in str(error):
                    raise
                time.sleep(4)
        aws("lambda", "wait", "function-active-v2", "--function-name", NAME)
    else:
        if fn.get("Environment", {}).get("Variables") != env:
            aws("lambda", "update-function-configuration", *args)
            aws("lambda", "wait", "function-updated-v2", "--function-name", NAME)
        if fn["CodeSha256"] != digest:
            aws("lambda", "update-function-code", "--function-name", NAME, "--zip-file", "fileb://" + str(path))
            aws("lambda", "wait", "function-updated-v2", "--function-name", NAME)


def provision(work, apply):
    account, topic, hosts = discover()
    dev = hosts["erp-dev"]
    instance, = aws("rds", "describe-db-instances", "--db-instance-identifier", SOURCE)["DBInstances"]
    param, = instance["DBParameterGroups"]
    option, = instance["OptionGroupMemberships"]
    network = dict(DBSubnetGroupName=instance["DBSubnetGroup"]["DBSubnetGroupName"],
                   VpcSecurityGroupIds=sorted(g["VpcSecurityGroupId"] for g in instance["VpcSecurityGroups"]),
                   DBParameterGroupName=param["DBParameterGroupName"], OptionGroupName=option["OptionGroupName"])
    if (not network["VpcSecurityGroupIds"] or instance["Engine"] != "postgres"
            or instance.get("StorageEncrypted") is not True):
        raise SystemExit("Expected encrypted development PostgreSQL with private networking")
    doc = aws("ssm", "describe-document", "--name", DOCUMENT, absent="InvalidDocument")
    role_arn = f"arn:aws:iam::{account}:role/{NAME}"
    fn_arn = f"arn:aws:lambda:{REGION}:{account}:function:{NAME}"
    role, fn, grants, group = verify(role_arn, fn_arn)
    print("Apply" if apply else "Preview only", NAME, "202701 onwards, private db.t4g.micro, backups off")
    if not doc:
        if not apply:
            print("Missing prerequisite", DOCUMENT)
            return
        raise SystemExit("Install the restricted SSM document first")
    doc = doc["Document"]
    if (doc["DocumentType"] != "Command" or doc["Status"] != "Active" or doc["Owner"] != account
            or [(p["Name"], p["Type"]) for p in doc["Parameters"]] != [("Month", "String")]):
        raise SystemExit("Unexpected SSM document")
    version = doc["DefaultVersion"]
    body = json.loads(aws("ssm", "get-document", "--name", DOCUMENT, "--document-version", version)["Content"])
    if (body.get("description") != "Verify only the temporary ERPDevRestoreDrill database"
            or body["parameters"]["Month"].get("allowedPattern") != "^20[0-9]{2}(0[1-9]|1[0-2])$"
            or len(body["mainSteps"]) != 1 or body["mainSteps"][0]["name"] != "verifyRestore"):
        raise SystemExit("Check the contents of the restricted SSM document")
    if not apply:
        return
    env = dict(TOPIC=topic, DEV=dev, ACCOUNT=account, NETWORK=json.dumps(network), DOC_VERSION=doc["DefaultVersion"])
    if not role:
        aws("iam", "create-role", "--role-name", NAME, "--description", OWNER,
            "--assume-role-policy-document", json.dumps(TRUST))
    aws("iam", "put-role-policy", "--role-name", NAME, "--policy-name", POLICY,
        "--policy-document", json.dumps(policy(account, topic, dev, network)))
    deploy(work, role_arn, env, fn)
    if not group:
        aws("logs", "create-log-group", "--log-group-name", GROUP)
    if not group or group.get("retentionInDays") != 30:
        aws("logs", "put-retention-policy", "--log-group-name", GROUP, "--retention-in-days", "30")
    payload, output = work / "probe.json", work / "response.json"
    payload.write_text(json.dumps({"action": "preview"}))
    result = aws("lambda", "invoke", "--function-name", NAME, "--payload", "fileb://" + str(payload), str(output))
    if result.get("FunctionError") or json.loads(output.read_text()).get("first") != "202701":
        raise SystemExit("Read-only Lambda preflight failed. Inspect its logs before scheduling.")
    print(output.read_text())
    aws("lambda", "put-function-event-invoke-config", "--function-name", NAME,
        "--maximum-retry-attempts", "0", "--maximum-event-age-in-seconds", "60")
    for mode, expression in SCHEDULES.items():
        rule = NAME + "-" + mode
        result = aws("events", "put-rule", "--name", rule, "--description", OWNER,
                     "--schedule-expression", expression, "--state", "ENABLED")
        if mode not in grants:
            aws("lambda", "add-permission", "--function-name", NAME, "--statement-id", mode,
                "--action", "lambda:InvokeFunction", "--principal", "events.amazonaws.com",
                "--source-arn", result["RuleArn"], "--source-account", account)
        target = dict(Id=mode, Arn=fn_arn, Input=json.dumps({"action": mode}),
                      RetryPolicy=dict(MaximumRetryAttempts=0, MaximumEventAgeInSeconds=60))
        result = aws("events", "put-targets", "--rule", rule, "--targets", json.dumps([target]))
        if result["FailedEntryCount"]:
            raise SystemExit(result["FailedEntries"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        provision(Path(root), args.apply)
