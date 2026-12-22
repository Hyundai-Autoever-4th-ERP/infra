#!/bin/bash
# Run once as an unprivileged systemd service on the isolated load generator.
set -euo pipefail
cd /home/ubuntu
umask 077
mkdir .business-run-started
export CHROME_BIN=$(venv/bin/python -c 'from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()')
test -x "$CHROME_BIN"
export PGHOST=$(cut -d: -f1 .pgpass)
[[ $PGHOST == erp250-lab-*.rds.amazonaws.com ]] || exit 2
export PGSSLMODE=require
profile() {
    psql -XAt -v ON_ERROR_STOP=1 -U postgres inventory_db -f db-profile.sql > "queries-$1.psv"
}
psql -X -v ON_ERROR_STOP=1 -U postgres inventory_db -c 'CREATE EXTENSION IF NOT EXISTS pg_stat_statements'
profile before
venv/bin/python collect.py before.json
(
    while true; do
        date +%s
        psql -XAt -U postgres inventory_db -c "select datname,state,count(*),count(*) filter(where wait_event_type='Lock') from pg_stat_activity where backend_type='client backend' group by 1,2;"
        sleep 2
    done
) >resources.log 2>&1 &
sampler=$!
trap 'kill "$sampler" 2>/dev/null || true' EXIT
code=0
venv/bin/python -u run.py || code=$?
profile after
venv/bin/python collect.py after.json
sleep 20
venv/bin/python collect.py settled.json
run=$(ls -dt run-* | head -1)
venv/bin/python report.py "$run" > result.json
echo "$code" > complete
exit "$code"
