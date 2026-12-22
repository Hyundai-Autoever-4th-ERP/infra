#!/usr/bin/env python3
"""Grant the two existing development instances only the telemetry access they use."""
import argparse
import json
import subprocess

REGION = "ap-northeast-2"


def aws(*args):
    data = subprocess.check_output(["aws", *args, "--region", REGION, "--output", "json"], text=True)
    return json.loads(data) if data.strip() else {}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    opts = parser.parse_args()
    account = aws("sts", "get-caller-identity")["Account"]
    roles = {}
    for name in ("erp-dev", "erp-jenkins"):
        node, = aws("ec2", "describe-instances", "--filters", f"Name=tag:Name,Values={name}",
                    "Name=instance-state-name,Values=running", "--query", "Reservations[].Instances[]")
        profile = node["IamInstanceProfile"]["Arn"].split("/")[-1]
        role, = aws("iam", "get-instance-profile", "--instance-profile-name", profile)["InstanceProfile"]["Roles"]
        roles[name] = role["RoleName"]
    if len(set(roles.values())) != 2:
        raise SystemExit("Use separate instance roles")
    param = f"arn:aws:ssm:{REGION}:{account}:parameter/erp/monitoring/jenkins"
    rds = f"arn:aws:rds:{REGION}:{account}:db:erp-trial-shared"
    restore = rds.rsplit(":", 1)[0] + ":erp-dev-restore-??????"
    policies = {
        "erp-jenkins": [dict(Action="ssm:PutParameter", Resource=param)],
        "erp-dev": [
            dict(Action="ssm:GetParameter", Resource=[param, param.rsplit("/", 1)[0] + "/external-watch",
                                                      param.rsplit("/", 1)[0] + "/restore-drill"]),
            dict(Action="cloudwatch:GetMetricData", Resource="*"),
            dict(Action="rds:DescribeDBInstances", Resource=[rds, restore]),
            dict(Action="rds:ListTagsForResource", Resource=restore),
        ],
    }
    for host, statements in policies.items():
        for stmt in statements:
            stmt["Effect"] = "Allow"
            stmt.setdefault("Condition", {}).setdefault("StringEquals", {})["aws:RequestedRegion"] = REGION
        print(host, [stmt["Action"] for stmt in statements])
        if opts.apply:
            aws("iam", "put-role-policy", "--role-name", roles[host], "--policy-name", "ERPDevTelemetry",
                "--policy-document", json.dumps(dict(Version="2012-10-17", Statement=statements)))


if __name__ == "__main__":
    main()
