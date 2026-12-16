#!/bin/sh
set -eu
cd "$(dirname "$0")"
test -x /usr/bin/docker
test -x /usr/bin/python3
docker compose -f compose.logs.yaml config -q
docker compose -f compose.logs.yaml pull --policy missing
install -d -m 750 /var/lib/erp-logs
install -d -m 700 -o 10001 -g 10001 /var/lib/erp-logs/loki /var/lib/erp-logs/state
install -d -m 2750 -o root -g 10001 /var/lib/erp-logs/feed
install -D -m 0644 alloy-export.py /usr/local/libexec/erp-alloy-export.py
install -m 0644 alloy-export.service /etc/systemd/system/erp-alloy-export.service
install -m 0644 alloy-export.timer /etc/systemd/system/erp-alloy-export.timer
systemctl daemon-reload
docker compose -f compose.logs.yaml up -d --force-recreate
systemctl enable --now erp-alloy-export.timer
systemctl start erp-alloy-export.service
