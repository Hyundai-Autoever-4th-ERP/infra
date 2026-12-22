#!/bin/sh
# Run on the development host before deploying the two application slots.
set -eu
cd /opt/erp
umask 077
install -d -m 700 .monitoring
key=.monitoring/app-metrics-key
if ! grep -q '^ERP_METRICS_KEY=' .env; then
    test ! -e "$key"
    printf '\nERP_METRICS_KEY=%s\n' "$(openssl rand -hex 32)" >> .env
fi
tmp=$(mktemp .monitoring/.app-key.XXXXXXXX)
trap 'rm -f "$tmp"' EXIT
sed -n 's/^ERP_METRICS_KEY=//p' .env > "$tmp"
test "$(wc -l < "$tmp")" -eq 1
grep -Eq '^[a-f0-9]{64}$' "$tmp"
if [ -e "$key" ]; then
    cmp -s "$key" "$tmp" || { echo 'Existing metrics keys differ' >&2; exit 1; }
else
    install -o 65534 -g 65534 -m 400 "$tmp" "$key"
fi
