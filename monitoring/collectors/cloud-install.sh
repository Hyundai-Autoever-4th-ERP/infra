#!/bin/sh
# Run after setting up the external watcher, node_exporter and protected smoke login files.
set -eu
cd "$(dirname "$0")"
grep -Eq '^i-[0-9a-f]{8,17}$' /etc/erp-jenkins-instance
test "$(stat -c %d /)" = "$(stat -c %d /var/lib)"
install -d -m 755 /var/lib/erp-metrics
for job in cloud-metrics db-sessions business-probe stack-watch redis-metrics; do
    test -s "$job.py"
    install -m 644 "$job.service" "$job.timer" /etc/systemd/system/
done
systemctl daemon-reload
for job in cloud-metrics db-sessions business-probe stack-watch redis-metrics; do
    systemctl enable --now "$job.timer"
done
systemctl start cloud-metrics.service
