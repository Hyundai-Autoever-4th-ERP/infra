#!/bin/sh
set -eu
cd "$(dirname "$0")"
export GRAFANA_PASSWORD_FILE=/opt/erp/.monitoring/grafana-password
docker compose ps --format '{{.Service}} {{.State}}'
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

for attempt in range(24):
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
        for panel in dashboard["panels"]:
            metrics(panel["targets"][0]["expr"])
        print("Grafana 9 panels, Prometheus, Redis blocklist and all 6 service probes OK")
        break
    except (OSError, ValueError, KeyError) as error:
        if attempt == 23:
            raise SystemExit(str(error))
        time.sleep(3)
PY
