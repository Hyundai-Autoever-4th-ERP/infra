#!/bin/sh
set -eu
cd "$(dirname "$0")"
export GRAFANA_PASSWORD_FILE=/opt/erp/.monitoring/grafana-password
docker compose --env-file /opt/erp/.env ps --format '{{.Service}} {{.State}}'
python3 - <<'PY'
import base64
import json
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path

token = base64.b64encode(b"admin:" + Path(os.environ["GRAFANA_PASSWORD_FILE"]).read_bytes().strip()).decode()
def grafana(path):
    req = urllib.request.Request("http://127.0.0.1:13000" + path, headers={"Authorization": "Basic " + token})
    with urllib.request.urlopen(req, timeout=4) as response:
        return json.load(response)

def metrics(expr):
    url = "http://127.0.0.1:19090/api/v1/query?" + urllib.parse.urlencode({"query": expr})
    with urllib.request.urlopen(url, timeout=4) as response:
        return json.load(response)["data"]["result"]

def prometheus(path):
    with urllib.request.urlopen("http://127.0.0.1:19090/api/v1/" + path, timeout=4) as response:
        return json.load(response)["data"]

for attempt in range(30):
    try:
        dashboard = grafana("/api/dashboards/uid/erp-dev")["dashboard"]
        if len(dashboard["panels"]) != 9 or grafana("/api/datasources/uid/erp-prom/health")["status"] != "OK":
            raise ValueError("Grafana dashboard or data source unavailable")
        services = {s["metric"]["instance"] for s in metrics('probe_success{job="service"} == 1')}
        if services != {"auth", "item", "inventory", "procurement", "sales", "notification"}:
            raise ValueError("Healthy services: " + ", ".join(sorted(services)))
        for expr in ['up{job="gateway"} == 1', 'erp_blocklist_available == 1']:
            if not metrics(expr):
                raise ValueError("Missing: " + expr)
        outbox = grafana("/api/dashboards/uid/erp-outbox")["dashboard"]
        if len(outbox["panels"]) != 15:
            raise ValueError("Outbox dashboard unavailable")
        uids = ["erp-dev", "erp-outbox", "erp-api", "erp-infra", "erp-containers", "erp-db", "erp-cicd", "erp-logs", "erp-delivery"]
        boards = [grafana("/api/dashboards/uid/" + uid)["dashboard"] for uid in uids]
        if grafana("/api/datasources/uid/erp-loki/health")["status"] != "OK":
            raise ValueError("Loki health check failed")
        for board in boards:
            if board["uid"] not in uids or len(board["links"]) != len(uids) - 1:
                raise ValueError("Dashboard or navigation missing")
            metrics(board["annotations"]["list"][0]["expr"])
        api = next(board for board in boards if board["uid"] == "erp-api")
        for phase in ("resolve", "connect", "tls", "processing"):
            queries = [t["expr"] for panel in api["panels"] for t in panel.get("targets", [])
                       if 'probe_http_duration_seconds' in t["expr"] and f'phase="{phase}"' in t["expr"]]
            if len(queries) != 1 or {s["metric"]["instance"] for s in metrics(queries[0])} != services:
                raise ValueError("Missing public health measurements: " + phase)
        # Idle gauges still return a sample at zero. Event rates may be empty on a quiet server.
        for expr in ['up{job="application"} == 1', 'hikaricp_connections_pending{job="application"}',
                     'hikaricp_connections_acquire_seconds_bucket{job="application"}']:
            if {row["metric"]["service"] for row in metrics(expr)} != {"item", "notification"}:
                raise ValueError("Missing application series: " + expr)
        for name in ("erp_sse_active", "erp_notification_delivery_seconds_bucket",
                     "erp_sse_changed_total", "erp_sse_poll_failures_total",
                     "erp_sse_poll_last_success_timestamp_seconds", "erp_sse_change_delay_seconds_bucket"):
            if not metrics(name + '{job="application",service="notification"}'):
                raise ValueError("Missing notification series: " + name)
        for expr in ["erp_relay_running == 1", "time() - erp_relay_last_poll_timestamp_seconds <= 150"]:
            if {row["metric"]["service"] for row in metrics(expr)} != {"sales", "procurement", "inventory"}:
                raise ValueError("Relay unavailable: " + expr)
        for panel in [p for board in boards if board["uid"] != "erp-logs" for p in board["panels"]]:
            for target in panel.get("targets", []):
                metrics(target["expr"])
        for expr in ['up{job="node"} == 1', 'up{job="cadvisor"} == 1', 'node_textfile_scrape_error == 0',
                     'node_filesystem_avail_bytes{mountpoint="/"} > 0', 'erp_container_memory_working_set_bytes',
                     'erp_container_cpu_cores', 'erp_rds_connections', 'erp_rds_cpu_percent',
                     'time() - erp_collector_timestamp_seconds < 240']:
            if not metrics(expr):
                raise ValueError("Missing infrastructure measurement: " + expr)
        if not prometheus("alertmanagers")["activeAlertmanagers"]:
            raise ValueError("No Alertmanager discovered")
        rules = [r for group in prometheus("rules")["groups"] for r in group["rules"]]
        if sum(r["type"] == "alerting" for r in rules) < 11 or any(r["health"] != "ok" for r in rules):
            raise ValueError("Pending or unhealthy monitoring rules")
        for expr in ['up{job="alertmanager"} == 1', 'up{job="outbox"} == 1',
                     'erp_outbox:scan_fresh', 'erp_notification_delivery_failed']:
            if not metrics(expr):
                raise ValueError("Missing: " + expr)
        stamp = float(metrics("erp_outbox_last_scan_timestamp_seconds")[0]["value"][1])
        if time.time() - stamp > 120 or stamp < int(os.getenv("MIN_SCAN_EPOCH", "0")):
            raise ValueError("Waiting for fresh aggregates")
        checked = {s["metric"]["service"] for s in metrics("erp_outbox:checked")}
        if checked != {"sales", "procurement", "inventory", "notification"}:
            raise ValueError("DB checks succeeded for: " + ", ".join(sorted(checked)))
        sources = {s["metric"]["service"]: s["value"][1] for s in metrics("erp_outbox_source_ready")}
        if set(sources) != {"sales", "procurement", "inventory"} or set(sources.values()) - {"0", "1"}:
            raise ValueError("Outbox readiness unavailable")
        print("Grafana", len(boards), "dashboards,", sum(len(b["panels"]) for b in boards), "panels")
        print("Prometheus, Loki, node, cAdvisor, RDS, Alertmanager, Redis blocklist and 6 service probes OK")
        print("Completed Jenkins jobs:", len(metrics("erp_jenkins_build_number")))
        print("Gateway histogram buckets:", len(metrics("erp_gateway_response_seconds_bucket")))
        print("Outbox sources (1 connected, 0 unconfigured):", sources)
        print("In-app failures:", metrics("erp_notification_delivery_failed")[0]["value"][1])
        break
    except (OSError, ValueError, KeyError, IndexError) as error:
        if attempt == 29:
            raise SystemExit(str(error))
        time.sleep(3)
PY
