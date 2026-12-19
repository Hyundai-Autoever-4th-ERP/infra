set -eu
cd /home/ubuntu
docker compose -p erp250 -f compose.json up -d
bash metrics.sh
# cgroup v2 counters are cumulative. Keep the container ID to detect restarts.
(
    while true; do
        now=$(date +%s)
        docker ps --no-trunc --format '{{.Names}} {{.ID}}' --filter name=erp250- |
        while read -r name id; do
            f="/sys/fs/cgroup/system.slice/docker-$id.scope/cpu.stat"
            if test -r "$f"; then
                awk -v t="$now" -v n="$name" -v id="$id" '/^(usage_usec|nr_periods|nr_throttled|throttled_usec) / {print t,n,id,$1,$2}' "$f"
            fi
        done
        sleep 5
    done
) >cpu.log &
while true; do date +%s; docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}'; sleep 10; done > app-stats.log
