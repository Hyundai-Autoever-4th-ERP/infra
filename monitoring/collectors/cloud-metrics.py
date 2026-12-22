#!/usr/bin/env python3
"""Publish only bounded identifiers and numeric samples to node_exporter's textfile collector."""
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time

REGION = "ap-northeast-2"
DB = "erp-trial-shared"
ROOT = Path("/var/lib/erp-metrics")
JOBS = {"erp-dev-release", "erp-auth", "erp-inventory", "erp-item",
        "erp-notification", "erp-procurement", "erp-sales", "infra"}
RDS = dict(cpu_percent="CPUUtilization", connections="DatabaseConnections",
           freeable_memory_bytes="FreeableMemory", free_storage_bytes="FreeStorageSpace",
           read_latency_seconds="ReadLatency", write_latency_seconds="WriteLatency")


def aws(*args):
    raw = subprocess.check_output(["aws", *args, "--region", REGION, "--output", "json"],
                                  timeout=15, text=True)
    return json.loads(raw) if raw.strip() else {}


def metric(key, value, **labels):
    if not math.isfinite(float(value)) or float(value) < 0:
        raise ValueError("Bad numeric measurement")
    suffix = ",".join(f'{k}="{v}"' for k, v in labels.items())
    return "erp_" + key + ("{" + suffix + "}" if suffix else "") + " " + str(float(value))


def jenkins(data, now):
    at = int(data["at"])
    if not 0 <= now - at < 240:
        raise ValueError("Jenkins measurements expired")
    yield metric("jenkins_report_timestamp_seconds", at)
    yield metric("jenkins_disk_used_percent", data["disk_used_pct"])
    yield metric("jenkins_memory_available_bytes", int(data["mem_avail_mib"]) * 1048576)
    for pipeline, job in data["jobs"].items():
        if pipeline in JOBS:
            for field, key in (("timestamp_seconds", "ts"), ("number", "number"),
                               ("duration_seconds", "duration_s"), ("success", "success")):
                yield metric("jenkins_build_" + field, job[key], pipeline=pipeline)


def pull_jenkins(now):
    value = aws("ssm", "get-parameter", "--name", "/erp/monitoring/jenkins")["Parameter"]["Value"]
    return jenkins(json.loads(value), now)


def epoch(stamp):
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


def cloud(now):
    queries = []
    def query(name, namespace, dim, target, key, period):
        queries.append(dict(Id=name, MetricStat=dict(Stat="Average", Period=period,
            Metric=dict(Namespace="AWS/" + namespace, MetricName=key,
                        Dimensions=[dict(Name=dim, Value=target)]))))
    for suffix, key in RDS.items():
        query("rds_" + suffix, "RDS", "DBInstanceIdentifier", DB, key, 60)
    instance = Path("/etc/erp-jenkins-instance").read_text().strip()
    if not re.fullmatch("i-[0-9a-f]{8,17}", instance):
        raise ValueError("Invalid instance ID")
    query("jenkins_cpu_percent", "EC2", "InstanceId", instance, "CPUUtilization", 300)
    values = aws("cloudwatch", "get-metric-data", "--start-time", str(now-900), "--end-time", str(now),
                 "--scan-by", "TimestampDescending", "--metric-data-queries", json.dumps(queries))
    for row in values["MetricDataResults"]:
        if row["Values"] and now - epoch(row["Timestamps"][0]) <= (900 if row["Id"].startswith("jenkins") else 360):
            yield metric(row["Id"], row["Values"][0])


def external(data, now):
    last = int(data["last"])
    yield metric("external_timestamp_seconds", last)
    if "backup_checked_at" in data:
        yield metric("rds_backup_checked_timestamp_seconds", int(data["backup_checked_at"]))
    checks = data["checks"] if 0 <= now - last < 240 else {}
    state = checks.get("backup")
    # Only a completed external check can report a healthy backup.
    code = {"pending": 1, "ok": 2, "stale": 3, "error": 4}.get(state, 0)
    yield metric("rds_backup_status", code)
    if code in (2, 3):
        yield metric("rds_backup_stale", int(code == 3))
    for host in ("ERP", "Grafana", "Jenkins"):
        yield metric("external_https", {"ok": 1, "failed": 0}.get(checks.get(host), 2), target=host)
    if checks.get("jenkins") in ("running", "stopped", "starting", "idle"):
        yield metric("jenkins_running", int(checks["jenkins"] == "running"))


def backups(now):
    value = aws("ssm", "get-parameter", "--name", "/erp/monitoring/external-watch")["Parameter"]["Value"]
    yield from external(json.loads(value), now)
    db, = aws("rds", "describe-db-instances", "--db-instance-identifier", DB)["DBInstances"]
    yield metric("rds_backup_retention_days", db["BackupRetentionPeriod"])


def containers(now):
    # Keep the Docker control socket out of both exporters. Map cgroups to controlled names here.
    listing = subprocess.check_output(["docker", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"],
                                      text=True, timeout=5)
    for line in listing.splitlines():
        cid, name = line.split()
        if not re.fullmatch(r"erp-(dev|logs|monitoring|relays)-[a-z0-9-]+", name) or not re.fullmatch("[a-f0-9]{64}", cid):
            continue
        yield metric("container_info", 1, id="/system.slice/docker-" + cid + ".scope", name=name)
        try:
            pid = Path("/sys/fs/cgroup/system.slice/docker-" + cid + ".scope/cgroup.procs").read_text().split()[0]
            proc = Path("/proc") / pid
            if (proc / "ns/net").samefile("/proc/self/ns/net"):
                continue
            lines = (proc / "net/dev").read_text().splitlines()[2:]
            rows = [line.split(":")[1].split() for line in lines if not line.strip().startswith("lo:")]
            for field, col in (("receive", 0), ("transmit", 8)):
                yield metric("container_network_" + field + "_bytes_total",
                             sum(int(r[col]) for r in rows), name=name)
        except (FileNotFoundError, ProcessLookupError, IndexError):
            continue


def main():
    now = int(time.time())
    results = []
    for fn in (containers, pull_jenkins, cloud, backups):
        try:
            measurements = list(fn(now))
            results.extend(measurements)
            ok = bool(measurements)
            if fn is backups:
                status = int(float(next(v.split()[-1] for v in measurements if v.startswith("erp_rds_backup_status "))))
                if status in (0, 1):
                    continue  # Not checked. Do not emit a successful or failed collector result.
                ok = status != 4
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            print(fn.__name__, type(exc).__name__, flush=True)
            ok = False
        results.append(metric("collector_ok", int(ok), source=fn.__name__))
    results.append(metric("collector_timestamp_seconds", now))
    tmp = ROOT / "current.tmp"
    tmp.write_text("\n".join(results) + "\n")
    os.replace(tmp, ROOT / "current.prom")


if __name__ == "__main__":
    main()
