#!/bin/sh
set -eu
date -u
free -m
docker stats --no-stream --format '{{.Name}} {{.MemUsage}} {{.CPUPerc}}'
curl -fsS --max-time 8 -o /dev/null -w 'vendors HTTP %{http_code}, %{time_total}s\n' 'https://3.35.239.80/api/v1/vendors?size=1'
