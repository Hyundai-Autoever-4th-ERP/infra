#!/usr/bin/env python3
"""Preview development CloudWatch alarms. Pass --apply to provision them from an admin workstation."""
import argparse
import json
import os
import re
import subprocess
import time

REGION = "ap-northeast-2"
DB = "erp-trial-shared"
TOPIC = "erp-dev-monitoring-alerts"
HOSTS = {"erp-dev": ("EC2", "개발 서버"), "erp-jenkins": ("Jenkins", "Jenkins 서버")}
ROLE = "erp-dev-host-alarm-publisher"
POLICY = "PublishERPDevAlarm"
RULES = {"ALARM": "erp-dev-host-alarm-triggered", "OK": "erp-dev-host-alarm-recovered"}
OWNER = "Managed by ERP infra monitoring/aws-alarms.py"
PREFIX = "ERP 개발 인프라 · "


def aws(service, command, *args, absent=None):
    proc = subprocess.run([os.environ.get("AWS_CLI", "aws"), service, command, *args,
                           "--region", REGION, "--output", "json"],
                          env={**os.environ, "AWS_PAGER": ""}, timeout=60, text=True, capture_output=True)
    if proc.returncode:
        if absent and f"({absent})" in proc.stderr:
            return None
        raise SystemExit(f"{service} {command} failed. {proc.stderr.strip()}")
    return json.loads(proc.stdout) if proc.stdout.strip() else {}


def discover():
    account = aws("sts", "get-caller-identity")["Account"]
    if not re.fullmatch("[0-9]{12}", account):
        raise SystemExit("Invalid account")
    topic = f"arn:aws:sns:{REGION}:{account}:{TOPIC}"
    attrs = aws("sns", "get-topic-attributes", "--topic-arn", topic)["Attributes"]
    if attrs["TopicArn"] != topic or attrs.get("KmsMasterKeyId"):
        raise SystemExit("Check the target topic or its KMS permissions first")
    dbs = aws("rds", "describe-db-instances", "--db-instance-identifier", DB)["DBInstances"]
    if [db["DBInstanceIdentifier"] for db in dbs] != [DB]:
        raise SystemExit("Expected exactly one development database")
    response = aws("ec2", "describe-instances", "--filters", "Name=tag:Name,Values=" + ",".join(HOSTS),
                   "Name=instance-state-name,Values=pending,running,stopping,stopped")
    hosts = {}
    for reservation in response["Reservations"]:
        for instance in reservation["Instances"]:
            name = next((t["Value"] for t in instance["Tags"] if t["Key"] == "Name"), None)
            if name not in HOSTS or name in hosts:
                raise SystemExit("Expected one EC2 instance per name")
            hosts[name] = instance["InstanceId"]
    if hosts.keys() != HOSTS.keys() or len(set(hosts.values())) != len(HOSTS):
        raise SystemExit("Development or Jenkins instance missing")
    return account, topic, hosts


def alarms(hosts, connections):
    result = {}

    def add(name, namespace, metric, threshold, description, *, host=None, period=60,
            count=5, statistic="Average", low=False):
        name = "ERPDev-" + name
        dimension = dict(Name="InstanceId", Value=host) if host else dict(Name="DBInstanceIdentifier", Value=DB)
        result[name] = dict(
            AlarmName=name, AlarmDescription=PREFIX + description, Namespace=namespace, MetricName=metric,
            Dimensions=[dimension], Period=period, EvaluationPeriods=count, DatapointsToAlarm=count,
            Statistic=statistic, Threshold=threshold, TreatMissingData="notBreaching",
            ComparisonOperator="LessThanThreshold" if low else "GreaterThanOrEqualToThreshold")

    for key, (name, label) in HOSTS.items():
        add(name + "-Status", "AWS/EC2", "StatusCheckFailed", 1, label + " 상태 검사 5분 연속 실패",
            host=hosts[key], statistic="Maximum")
        # EC2 basic monitoring publishes one CPU sample every five minutes.
        add(name + "-CPU", "AWS/EC2", "CPUUtilization", 90, label + " 5분 평균 CPU 사용률 90% 이상",
            host=hosts[key], period=300, count=1)
    add("RDS-CPU", "AWS/RDS", "CPUUtilization", 90, "개발 DB CPU 사용률 5분 연속 90% 이상")
    add("RDS-Memory", "AWS/RDS", "FreeableMemory", 80 * 1024**2, "개발 DB 가용 메모리 5분 연속 80 MiB 미만", low=True)
    add("RDS-Storage", "AWS/RDS", "FreeStorageSpace", 2 * 1024**3, "개발 DB 남은 공간 5분 연속 2 GiB 미만", low=True)
    add("RDS-Connections", "AWS/RDS", "DatabaseConnections", connections, f"개발 DB 연결 5분 연속 {connections}개 이상")
    add("BackupStale", "ERP/Dev", "BackupStale", 1, "개발 DB 백업 지연 또는 실패", count=1, statistic="Maximum")
    result["ERPDev-BackupStale"]["TreatMissingData"] = "ignore"
    add("ExternalWatch", "ERP/Dev", "ExternalWatchCompleted", 1, "외부 감시 완료 신호가 5분 동안 없음",
        statistic="Maximum", low=True)
    result["ERPDev-ExternalWatch"].update(Dimensions=[], TreatMissingData="breaching")
    return result


def delivery(account, topic, names):
    # A dedicated target execution role keeps the existing SNS topic policy intact.
    source = [f"arn:aws:events:{REGION}:{account}:rule/{rule}" for rule in RULES.values()]
    trust = {"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Principal": {"Service": "events.amazonaws.com"}, "Action": "sts:AssumeRole",
        "Condition": {"ArnEquals": {"aws:SourceArn": sorted(source)}, "StringEquals": {"aws:SourceAccount": account}}
    }]}
    grant = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": "sns:Publish", "Resource": topic}
    ]}
    rules = {}
    for state, name in RULES.items():
        detail = {"state": {"value": [state]}}
        message = "[ERP 장애] <alarm> 경보가 발생했습니다. Grafana와 AWS 콘솔을 확인해 주세요."
        if state == "OK":
            detail["previousState"] = {"value": ["ALARM"]}
            message = "[ERP 경보 해제] <alarm> 상태가 OK로 바뀌었습니다. 예약 종료로 지표 수집이 멈춘 경우에도 해제될 수 있습니다."
        pattern = {
            "source": ["aws.cloudwatch"], "detail-type": ["CloudWatch Alarm State Change"],
            "account": [account], "region": [REGION], "detail": detail,
            "resources": [f"arn:aws:cloudwatch:{REGION}:{account}:alarm:{key}" for key in names]
        }
        target = dict(Id="notify-erp-dev", Arn=topic, RoleArn=f"arn:aws:iam::{account}:role/{ROLE}",
                      InputTransformer=dict(
                          InputPathsMap=dict(alarm="$.detail.alarmName", criteria="$.detail.configuration.description",
                                             at="$.time"),
                          InputTemplate=json.dumps(message + " 경보 기준은 <criteria>입니다. 변경 시각은 <at>입니다.",
                                                   ensure_ascii=False)))
        rules[name] = (pattern, target)
    return trust, grant, rules


def check_existing(configs, trust, grant, rules):
    # Refuse to repurpose another team's role, rules or actions on a name collision.
    current = aws("cloudwatch", "describe-alarms", "--alarm-names", *configs,
                  "--alarm-types", "MetricAlarm", "CompositeAlarm")
    if current.get("CompositeAlarms"):
        raise SystemExit("An alarm name is already in use")
    for old in current["MetricAlarms"]:
        config = configs[old["AlarmName"]]
        if (not old.get("AlarmDescription", "").startswith(PREFIX)
                or any(old.get(key) != config[key] for key in ("Namespace", "MetricName", "Dimensions"))
                or any(old.get(key) for key in ("OKActions", "AlarmActions", "InsufficientDataActions"))):
            raise SystemExit("Refusing to replace an unmanaged alarm")
    for name, (_, target) in rules.items():
        rule = aws("events", "describe-rule", "--name", name, absent="ResourceNotFoundException")
        if rule:
            targets = aws("events", "list-targets-by-rule", "--rule", name)["Targets"]
            if (rule.get("Description") != OWNER or rule.get("ScheduleExpression")
                    or any(t.get(k) != target[k] for t in targets for k in ("Id", "Arn", "RoleArn"))):
                raise SystemExit("Refusing to replace an unmanaged rule or target")
    existing = aws("iam", "get-role", "--role-name", ROLE, absent="NoSuchEntity")
    if not existing:
        return False, False
    role = existing["Role"]
    policies = aws("iam", "list-role-policies", "--role-name", ROLE)["PolicyNames"]
    if (role.get("Description") != OWNER or role["AssumeRolePolicyDocument"] != trust
            or role.get("Path") != "/" or set(policies) - {POLICY}
            or aws("iam", "list-attached-role-policies", "--role-name", ROLE)["AttachedPolicies"]):
        raise SystemExit("Unexpected execution role configuration")
    if policies:
        policy = aws("iam", "get-role-policy", "--role-name", ROLE, "--policy-name", POLICY)
        if policy["PolicyDocument"] != grant:
            raise SystemExit("Unexpected execution role permissions")
    return True, bool(policies)


def provision(connections, apply):
    account, topic, hosts = discover()
    configs = alarms(hosts, connections)
    trust, grant, rules = delivery(account, topic, configs)
    has_role, has_policy = check_existing(configs, trust, grant, rules)
    print("Apply" if apply else "Preview only", REGION, topic, ROLE, *rules)
    for name, config in configs.items():
        print(name, config["AlarmDescription"])
    if not apply:
        return
    if not has_role:
        aws("iam", "create-role", "--role-name", ROLE, "--description", OWNER,
            "--assume-role-policy-document", json.dumps(trust))
    if not has_policy:
        aws("iam", "put-role-policy", "--role-name", ROLE, "--policy-name", POLICY,
            "--policy-document", json.dumps(grant))
    for name, (pattern, target) in rules.items():
        aws("events", "put-rule", "--name", name, "--description", OWNER,
            "--event-pattern", json.dumps(pattern), "--state", "ENABLED")
        for attempt in range(4):
            result = aws("events", "put-targets", "--rule", name, "--targets", json.dumps([target]))
            if result["FailedEntryCount"] == 0:
                break
            if attempt == 3:
                raise SystemExit(f"Delivery setup failed for {name}. {result['FailedEntries']}")
            time.sleep(3)
    for config in configs.values():
        aws("cloudwatch", "put-metric-alarm", "--cli-input-json", json.dumps(config))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--connections", type=int, default=70)
    args = parser.parse_args()
    if args.connections <= 0:
        parser.error("--connections must be positive")
    provision(args.connections, args.apply)
