#!/bin/sh
set -eu
public_base=${ERP_SMOKE_BASE:-https://cog-erp.duckdns.org}
date -u '+%FT%TZ'
awk '/^MemAvailable:/ {printf "available=%dMiB ",$2/1024} /^SwapTotal:/ {total=$2} /^SwapFree:/ {printf "swap_used=%dMiB\n",(total-$2)/1024}' /proc/meminfo
docker stats --no-stream --format '{{.Name}} {{.MemUsage}} {{.CPUPerc}}'
curl -fsS --max-time 8 -o /dev/null -w 'procurement health HTTP %{http_code}, %{time_total}s\n' "$public_base/health/procurement"
