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
        if len(outbox["panels"]) != 11:
            raise ValueError("Outbox dashboard unavailable")
        for panel in dashboard["panels"] + outbox["panels"]:
            for target in panel.get("targets", []):
                metrics(target["expr"])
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
        if checked != {"procurement", "inventory", "notification"}:
            raise ValueError("DB checks succeeded for: " + ", ".join(sorted(checked)))
        sources = {s["metric"]["service"]: s["value"][1] for s in metrics("erp_outbox_source_ready")}
        if set(sources) != {"procurement", "inventory"} or set(sources.values()) - {"0", "1"}:
            raise ValueError("Outbox readiness unavailable")
        print("Grafana 9 + 11 panels, Prometheus, Alertmanager, Redis blocklist and 6 service probes OK")
        print("Outbox sources (1 connected, 0 unconfigured):", sources)
        print("In-app failures:", metrics("erp_notification_delivery_failed")[0]["value"][1])
        break
    except (OSError, ValueError, KeyError, IndexError) as error:
        if attempt == 29:
            raise SystemExit(str(error))
        time.sleep(3)
PY
