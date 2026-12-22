#!/bin/sh
set -eu
checks=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
sh "$checks/../../monitoring/stage.sh" "$tmp/monitoring"
cd "$tmp/monitoring"
export GRAFANA_PASSWORD_FILE=/dev/null
export SALES_DB_URL=test INVENTORY_DB_URL=test PROCUREMENT_DB_URL=test NOTIFICATION_DB_URL=test
export SALES_DB_PASSWORD=test INVENTORY_DB_PASSWORD=test PROCUREMENT_DB_PASSWORD=test NOTIFICATION_DB_PASSWORD=test
for script in prepare-app-metrics.sh activate.sh cloud-install.sh collect-outbox.sh prepare-alerting.sh verify.sh; do sh -n "$script"; done
docker compose config --quiet
# Docker omits host port bindings on containers attached only to internal networks.
docker compose config --format json | docker run --rm -i python:3.13-alpine python -c '
import json, sys
cfg = json.load(sys.stdin)
proxy = cfg["services"]["app-metrics"]
assert set(proxy["networks"]) == {"metrics-loopback", "item-clients", "notify-in-gateway"}
bridge = cfg["networks"]["metrics-loopback"]
assert not bridge.get("internal") and not bridge.get("external")
assert bridge.get("driver", "bridge") == "bridge"
port, = proxy["ports"]
assert port["host_ip"] == "127.0.0.1" and port["published"] == "19116" and port["target"] == 19116
print("Application metrics loopback binding validated")
'
prom=$(docker compose config --images | grep '^prom/prometheus:')
probe=$(docker compose config --images | grep '^prom/blackbox-exporter:')
# The Jenkins agent and Docker daemon do not share the workspace path.
COPYFILE_DISABLE=1 tar -cf - prometheus.yml alerts.yml test-rules.yml | \
    docker run --rm -i --entrypoint /bin/sh -w /tmp "$prom" -ec '
        tar -xf -
        /bin/promtool check config prometheus.yml
        /bin/promtool test rules test-rules.yml
    '
docker run --rm -i "$probe" --config.file=/dev/stdin --config.check < probes.yml

am=$(docker compose config --images | grep '^prom/alertmanager:')
sed 's/__ERP_SNS_TOPIC_ARN__/arn:aws:sns:ap-northeast-2:123456789012:erp-dev-monitoring-alerts/' alertmanager.yml | \
    docker run --rm -i --entrypoint /bin/amtool "$am" check-config /dev/stdin
docker run --rm -i --user 65534:65534 --entrypoint sh nginx@sha256:839a46320b970364a4b36235bc6460ebd59ef390e04aee23c55ade270301fc5c -ec 'cat > /tmp/app.conf; nginx -t -c /tmp/app.conf' < app-metrics.conf
sh "$checks/test-outbox.sh"
sh "$checks/test-logs.sh"

# Validate the virtual host with a disposable certificate, without contacting the CA.
sh -n setup-https.sh
openssl req -x509 -nodes -newkey rsa:2048 -days 1 -subj '/CN=cog-monitor.duckdns.org' \
    -out "$tmp/fullchain.pem" -keyout "$tmp/privkey.pem" 2>/dev/null
cat nginx-grafana-http.conf nginx-grafana.conf nginx-metrics.conf > "$tmp/monitor.conf"
COPYFILE_DISABLE=1 tar -C "$tmp" -cf - monitor.conf fullchain.pem privkey.pem | \
    docker run --rm -i --entrypoint /bin/sh nginx:stable-alpine@sha256:839a46320b970364a4b36235bc6460ebd59ef390e04aee23c55ade270301fc5c -ec '
        mkdir -p /etc/letsencrypt/live/cog-monitor.duckdns.org
        cd /etc/letsencrypt/live/cog-monitor.duckdns.org
        tar -xf -
        mv monitor.conf /etc/nginx/conf.d/
        echo "proxy_pass http://127.0.0.1:8080;" > /etc/nginx/erp-gateway-route.inc
        nginx -t
    '
