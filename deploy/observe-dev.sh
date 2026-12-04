#!/bin/sh
set -eu
date -u '+%FT%TZ'
awk '/^MemAvailable:/ {printf "available=%dMiB ",$2/1024} /^SwapTotal:/ {total=$2} /^SwapFree:/ {printf "swap_used=%dMiB\n",(total-$2)/1024}' /proc/meminfo
docker stats --no-stream --format '{{.Name}} {{.MemUsage}} {{.CPUPerc}}'
curl -fsS --max-time 8 -o /dev/null -w 'procurement health HTTP %{http_code}, %{time_total}s\n' 'https://3.35.239.80/health/procurement'
