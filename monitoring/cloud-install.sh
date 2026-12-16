#!/bin/sh
set -eu
cd "$(dirname "$0")"
grep -Eq '^i-[0-9a-f]{8,17}$' /etc/erp-jenkins-instance
test "$(stat -c %d /)" = "$(stat -c %d /var/lib)"
install -d -m 755 /var/lib/erp-metrics
install -m 644 cloud-metrics.service cloud-metrics.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now cloud-metrics.timer
systemctl start cloud-metrics.service
