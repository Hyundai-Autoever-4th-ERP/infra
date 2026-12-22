#!/bin/sh
# monitoring/stage.sh로 준비한 파일을 개발 EC2의 /opt/erp/monitoring에 복사한 뒤 그곳에서 ./activate.sh를 실행한다.
set -eu
cd "$(dirname "$0")"
test -s /etc/nginx/erp-gateway-route.inc
test -f /opt/erp/blue-green/enabled
export GRAFANA_PASSWORD_FILE=/opt/erp/.monitoring/grafana-password
install -d -m 700 /opt/erp/.monitoring
if [ ! -s "$GRAFANA_PASSWORD_FILE" ]; then
    (umask 077; openssl rand -hex 32 > "$GRAFANA_PASSWORD_FILE")
fi
chown 472:472 "$GRAFANA_PASSWORD_FILE"
chmod 400 "$GRAFANA_PASSWORD_FILE"
./prepare-app-metrics.sh
./prepare-alerting.sh
./cloud-install.sh
./alloy-install.sh
docker compose --env-file /opt/erp/.env config -q
docker compose --env-file /opt/erp/.env pull --policy missing
target=/etc/nginx/conf.d/erp-metrics.conf
backup=$(mktemp)
trap 'rm -f "$backup"' EXIT
if [ -f "$target" ]; then cp "$target" "$backup"; fi
install -m 644 nginx-metrics.conf "$target"
if ! nginx -t; then
    if [ -s "$backup" ]; then install -m 644 "$backup" "$target"; else rm -f "$target"; fi
    exit 1
fi
systemctl reload nginx
# Recreate to pick up new config files, while keeping the TSDB and Grafana volumes.
docker compose --env-file /opt/erp/.env up -d --force-recreate
