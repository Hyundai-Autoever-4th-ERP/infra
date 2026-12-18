set -eu
cd /home/ubuntu
docker compose -p erp250 -f compose.json up -d
bash metrics.sh
while true; do date +%s; docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}'; sleep 10; done > app-stats.log
