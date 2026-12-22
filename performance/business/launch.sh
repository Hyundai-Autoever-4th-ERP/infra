#!/bin/bash
set -euo pipefail
cd "$1"
export PATH="$HOME/.docker/bin:/usr/local/bin:/usr/bin:/bin"
ulimit -n 4096
src="$2"
# An external supervisor can restart the job even after a threshold failure.
if ! mkdir .business-run-started; then
  echo "Already started in this directory. Preserve the existing results." >&2
  exit 1
fi
cp "$src/scenarios/business.js" .
venv/bin/python "$src/analysis/collect.py" before.json
(
  while true; do
    date +%s
    docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' |grep ^erp250-
    docker exec erp250-db-1 psql -U postgres inventory_db -Atc "select datname,state,count(*),count(*) filter(where wait_event_type='Lock') from pg_stat_activity where backend_type='client backend' group by 1,2;"
    sleep 10
  done
) >resources.log 2>&1 &
sampler=$!
trap 'kill "$sampler" 2>/dev/null || true' EXIT
code=0
venv/bin/python -u "$src/run.py" || code=$?
venv/bin/python "$src/analysis/collect.py" after.json
sleep 20
venv/bin/python "$src/analysis/collect.py" settled.json
echo "exit=$code"
exit "$code"
