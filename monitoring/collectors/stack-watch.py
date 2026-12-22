#!/usr/bin/env python3
"""Expose bounded, read-only diagnostics as atomic node_exporter samples."""
from collections import Counter
from datetime import datetime
import http.client
import json
import math
from pathlib import Path
import re
import socket
import ssl
import subprocess
import time
from urllib.parse import urlencode

OUTPUT = Path("/var/lib/erp-metrics/stack-watch.prom")
STATE = Path("/var/lib/erp-stack-watch/docker.json")
DOMAINS = ("cog-erp.duckdns.org", "cog-monitor.duckdns.org", "cog-jenkins.duckdns.org")
NAME = re.compile(r"erp-(dev|logs|monitoring|relays)-[a-z0-9-]{1,80}")
RELAYS = {f"erp-relays-{s}-1": s for s in ("sales", "inventory", "procurement")}
FAILURES = (OSError, ValueError, KeyError, IndexError, TypeError,
            subprocess.SubprocessError, http.client.HTTPException)


def local(port, path):
    # Only loopback, without environment proxies or redirects.
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        client.request("GET", path)
        response = client.getresponse()
        if response.status != 200:
            raise ValueError("Unhealthy monitoring endpoint")
        body = response.read(1024**2)
        if len(body) == 1024**2:
            raise ValueError("Oversized response")
        return body.decode()
    finally:
        client.close()


def total(text, key, label=None):
    values = []
    for line in text.splitlines():
        if not line.startswith((key + "{", key + " ")):
            continue
        sample, value = line.rsplit(" ", 1)
        if label and label not in sample:
            continue
        value = float(value)
        if not math.isfinite(value) or value < 0:
            raise ValueError("Invalid sample")
        values.append(value)
    if not values:
        raise ValueError("Missing source metric")
    return sum(values)


def alloy(now):
    local(12345, "/-/ready")
    metrics = local(12345, "/metrics")
    if not total(metrics, "loki_source_file_files_active_total", 'component_id="loki.source.file.events"'):
        raise ValueError("Missing input file")
    local_writer = 'component_id="loki.write.local"'
    return {
        "alloy_dropped_entries_total": total(metrics, "loki_write_dropped_entries_total", local_writer),
        "alloy_batch_retries_total": total(metrics, "loki_write_batch_retries_total", local_writer),
    }


def alertmanager(now):
    local(19093, "/-/ready")
    metrics = local(19093, "/metrics")
    if total(metrics, "alertmanager_config_last_reload_successful") != 1:
        raise ValueError("Alertmanager configuration failed")
    failed = total(metrics, "alertmanager_notifications_failed_total", 'integration="sns"')
    return {"alertmanager_sns_failed_total": failed}


def loki(now):
    params = urlencode(dict(query='{job="erp",kind="scan",service="collector"}',
                            start=(now - 600) * 10**9, end=now * 10**9, limit=1, direction="backward"))
    result = json.loads(local(13100, "/loki/api/v1/query_range?" + params))
    if result["status"] != "success" or result["data"]["resultType"] != "streams":
        raise ValueError("Invalid Loki response")
    stamp, healthy = 0, 0
    for stream in result["data"]["result"]:
        for ns, line in stream["values"]:
            seconds = int(ns) // 10**9
            row = json.loads(line)
            if not now - 600 <= seconds <= now or row["kind"] != "scan" or row["service"] != "collector":
                raise ValueError("Unexpected scan")
            if seconds > stamp:
                stamp = seconds
                healthy = int(row["level"] == "INFO" and row["containers"] > 0 and not row["errors"])
    return {"loki_last_scan_timestamp_seconds": stamp, "loki_scan_ok": healthy}


def command(*args, timeout=4):
    return subprocess.check_output(args, text=True, timeout=timeout, stderr=subprocess.DEVNULL)


def sns(now):
    # Alertmanager can publish successfully while SNS fails to deliver downstream.
    metric = dict(Namespace="AWS/SNS", MetricName="NumberOfNotificationsFailed",
                  Dimensions=[dict(Name="TopicName", Value="erp-dev-monitoring-alerts")])
    query = dict(Id="failed", MetricStat=dict(Metric=metric, Stat="Sum", Period=60))
    end = now // 60 * 60
    data = json.loads(command("aws", "cloudwatch", "get-metric-data", "--region", "ap-northeast-2",
                              "--start-time", str(end - 900), "--end-time", str(end), "--output", "json",
                              "--metric-data-queries", json.dumps([query]), timeout=12))
    series, = data["MetricDataResults"]
    if series["Id"] != "failed" or series["StatusCode"] != "Complete":
        raise ValueError("Incomplete SNS query")
    # An idle topic emits no samples. An unsuccessful query is reported separately.
    return {"sns_delivery_failures_15m": sum(series["Values"])}


def expiry(domain):
    context = ssl.create_default_context()
    with socket.create_connection((domain, 443), timeout=3) as conn:
        with context.wrap_socket(conn, server_hostname=domain) as tls:
            return ssl.cert_time_to_seconds(tls.getpeercert()["notAfter"])


def last_poll(log, now):
    # Only accept the numeric timestamp emitted by our relay health check.
    history = json.loads(log) or []
    if not history:
        return 0
    value = history[-1].get("Output", "").strip()
    if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) > now + 5:
        return 0
    return int(value)


def docker(now):
    # RestartCount is scoped to a container ID. Recreating a slot is not a crash.
    rows = command("docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}} {{.Names}}")
    ids = [cid for cid, name in (line.split() for line in rows.splitlines())
           if NAME.fullmatch(name) and re.fullmatch("[a-f0-9]{64}", cid)]
    if not ids:
        raise ValueError("No ERP containers")
    details = command("docker", "inspect", "--type", "container", "--format",
                      "{{.Id}} {{.Name}} {{.RestartCount}} {{.State.StartedAt}} {{.State.Status}} "
                      '{{if and .Config.Labels (eq (index .Config.Labels "com.docker.compose.project") "erp-relays") (index .State "Health")}}'
                      "{{json .State.Health.Log}}{{else}}null{{end}}", *ids)
    saved = json.loads(STATE.read_text()) if STATE.exists() else {}
    previous = saved.get("counts", {})
    cutoff = now - 300
    restarts = [r for r in saved.get("restarts", []) if cutoff < r[0] <= now]
    counts = {}
    names = set()
    relays = {}
    for row in details.splitlines():
        cid, path, count, started, status, health = row.split(maxsplit=5)
        name = path.lstrip("/")
        if not NAME.fullmatch(name) or cid not in ids:
            continue
        names.add(name)
        if name in RELAYS:
            relays[name] = (int(status == "running"), last_poll(health, now))
        counts[cid] = int(count)
        if counts[cid]:
            stamp = int(datetime.fromisoformat(started.split(".")[0].rstrip("Z") + "+00:00").timestamp())
            delta = counts[cid] - previous.get(cid, counts[cid] - 1)
            if delta > 0 and cutoff < stamp <= now:
                restarts.append([stamp, name, delta])

    # OOMKilled is cleared on automatic restart. Keep observed Docker OOM events for 5 minutes.
    ooms = {k: v for k, v in saved.get("ooms", {}).items() if cutoff < v[0] <= now}
    events = command("docker", "events", "--since", str(cutoff), "--until", str(now),
                     "--filter", "type=container", "--filter", "event=oom",
                     "--format", "{{.TimeNano}} {{.Actor.ID}} {{.Actor.Attributes.name}}")
    for line in events.splitlines():
        nanos, cid, name = line.split()
        stamp = int(nanos) // 10**9
        if cutoff < stamp <= now and NAME.fullmatch(name) and re.fullmatch("[a-f0-9]{64}", cid):
            ooms[nanos + cid] = [stamp, name]
    fresh = STATE.with_suffix(".tmp")
    fresh.write_text(json.dumps(dict(counts=counts, restarts=restarts, ooms=ooms)))
    fresh.replace(STATE)
    restart_counts = Counter()
    for _, name, delta in restarts:
        restart_counts[name] += delta
    oom_counts = Counter(name for _, name in ooms.values())
    samples = {}
    for name, service in RELAYS.items():
        running, stamp = relays.get(name, (0, 0))
        samples[f'relay_running{{service="{service}"}}'] = running
        samples[f'relay_last_poll_timestamp_seconds{{service="{service}"}}'] = stamp
    for name in sorted(names | restart_counts.keys() | oom_counts.keys()):
        samples[f'container_restarts_5m{{name="{name}"}}'] = restart_counts[name]
        samples[f'container_oom_5m{{name="{name}"}}'] = oom_counts[name]
    return samples


def main():
    now = int(time.time())
    output = {"stack_watch_timestamp_seconds": now}
    for probe in (loki, alloy, alertmanager, sns, docker):
        try:
            samples = probe(int(time.time()))
            if not samples or any(not math.isfinite(v) or v < 0 for v in samples.values()):
                raise ValueError("Missing or invalid measurement")
            output.update(samples)
            ok = 1
        except FAILURES as exc:
            print(probe.__name__, type(exc).__name__, flush=True)
            ok = 0
        output[f'stack_watch_ok{{source="{probe.__name__}"}}'] = ok
    for domain in DOMAINS:
        try:
            output[f'tls_expiry_timestamp_seconds{{domain="{domain}"}}'] = expiry(domain)
            ok = 1
        except FAILURES as exc:
            print(domain, type(exc).__name__, flush=True)
            ok = 0
        output[f'tls_probe_success{{domain="{domain}"}}'] = ok
    tmp = OUTPUT.with_suffix(".tmp")
    tmp.write_text("".join(f"erp_{key} {value}\n" for key, value in output.items()))
    tmp.replace(OUTPUT)


if __name__ == "__main__":
    main()
