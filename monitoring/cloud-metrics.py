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


def stale_backup(db, snapshots, now):
    if not db["BackupRetentionPeriod"] or not snapshots:
        return True
    latest = max(epoch(s["SnapshotCreateTime"]) for s in snapshots)
    return now - latest > 30 * 3600 or not db.get("LatestRestorableTime") or now - epoch(db["LatestRestorableTime"]) > 3600


def backups(now):
    db, = aws("rds", "describe-db-instances", "--db-instance-identifier", DB)["DBInstances"]
    yield metric("rds_backup_retention_days", db["BackupRetentionPeriod"])
    # No alarm during a scheduled stop, initial activation, or the first hour after startup.
    if db["DBInstanceStatus"] != "available" or now < epoch("2026-12-16T20:45:00+09:00"):
        return
    if float(Path("/proc/uptime").read_text().split()[0]) < 3600:
        return
    snapshots = aws("rds", "describe-db-snapshots", "--db-instance-identifier", DB, "--snapshot-type", "automated")
    ready = [s for s in snapshots["DBSnapshots"] if s["Status"] == "available"]
    stale = int(stale_backup(db, ready, now))
    aws("cloudwatch", "put-metric-data", "--namespace", "ERP/Dev", "--metric-name", "BackupStale",
        "--dimensions", "DBInstanceIdentifier=" + DB, "--value", str(stale))
    yield metric("rds_backup_stale", stale)


def containers(now):
    # Keep the Docker control socket out of both exporters. Map cgroups to controlled names here.
    listing = subprocess.check_output(["docker", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"],
                                      text=True, timeout=5)
    for line in listing.splitlines():
        cid, name = line.split()
        if not re.fullmatch(r"erp-(dev|logs|monitoring)-[a-z0-9-]+", name) or not re.fullmatch("[a-f0-9]{64}", cid):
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
