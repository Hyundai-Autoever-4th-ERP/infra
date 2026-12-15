#!/usr/bin/env bash
# Migrate the running single-container development stack, using its exact image pins.
public_base=${ERP_SMOKE_BASE:-https://cog-erp.duckdns.org}
set -Eeuo pipefail
cd /opt/erp
exec 9>.deploy.lock
flock -x 9
root=/opt/erp
https=/etc/nginx/conf.d/erp-https.conf
route=/etc/nginx/erp-gateway-route.inc
domains=(auth item inventory procurement sales notification)
legacy=(gateway)
blue=(gateway-blue)
slots=(gateway-blue gateway-green)
base=(docker compose --env-file .env --env-file deployed.env -f compose.dev.yaml)
overlay=(docker compose --env-file .env --env-file deployed.env --env-file blue-green/slots.env -f compose.dev.yaml -f compose.blue-green.yaml)
for domain in "${domains[@]}"; do
    legacy+=("erp-$domain")
    blue+=("$domain-blue")
    slots+=("$domain-blue" "$domain-green")
done
if [[ -e blue-green || -e $route ]]; then
    echo "Existing slot configuration found. Inspect the deployment state before migration." >&2
    exit 1
fi
if [[ -s .gateway-release ]]; then
    read -r _ _ _ state _ < .gateway-release
    case "$state" in verified|restored) ;; *) echo "Outstanding Gateway release: $state" >&2; exit 1 ;; esac
fi
test "$(grep -c 'proxy_pass http://127.0.0.1:8080;' "$https")" = 1
./check-dev-api.sh api-gateway
backup=$(mktemp -d "$root/.before-blue-green.XXXXXX")
cp -a deployed.env "$https" "$backup/"
for svc in "${legacy[@]}"; do
    id=$("${base[@]}" ps -q "$svc")
    ref=$(docker inspect -f '{{.Config.Image}}' "$id")
    domain=${svc#erp-}
    key=${domain^^}_IMAGE
    grep -Fxq "$key=$ref" deployed.env
    pid=$(docker inspect -f '{{.State.Pid}}' "$id")
    cg=$(awk -F: '$1==0 {print $3}' "/proc/$pid/cgroup")
    peak=$(cat "/sys/fs/cgroup$cg/memory.peak")
    budget=$(( (peak + 1048575) / 1048576 + 512 ))
    name=$svc
    [[ $svc != gateway ]] || name=api-gateway
    echo "$budget" > "$backup/$name.min-available-mib"
done
# Capture the running Sales API contract before the legacy containers release their names.
empty_sales=$(curl -fsS --max-time 15 "$public_base/docs/sales" |
    python3 -c 'import json,sys; s=json.load(sys.stdin); assert s["openapi"] and isinstance(s["paths"],dict); print(str(not s["paths"]).lower())')
migrating=false
rollback() {
    trap - ERR INT TERM
    set +e
    echo "Migration failed. Restoring legacy containers from $backup" >&2
    if "$migrating"; then
        "${overlay[@]}" --profile slots rm -s -f "${slots[@]}" domain-router gateway
        cp -a "$backup/deployed.env" .
        "${base[@]}" up -d --pull never "${legacy[@]}"
        cp -a "$backup/erp-https.conf" "$https"
        nginx -t && systemctl reload nginx
    fi
    [[ ! -e blue-green ]] || mv blue-green "$backup/slot-state"
    [[ ! -e $route ]] || mv "$route" "$backup/gateway-route.inc"
    exit 1
}
trap rollback ERR INT TERM
python3 blue-green.py init
cp "$backup/"*.min-available-mib blue-green/
"${overlay[@]}" --profile slots config -q
# Pull only the two fixed infrastructure helpers before the service interruption.
"${overlay[@]}" pull --policy missing gateway domain-router
migrating=true
"${base[@]}" rm -s -f "${legacy[@]}"
"${overlay[@]}" up -d --pull never gateway domain-router "${blue[@]}"
sed -i 's#proxy_pass http://127.0.0.1:8080;#include /etc/nginx/erp-gateway-route.inc;#' "$https"
nginx -t
systemctl reload nginx
ready=false
for attempt in {1..45}; do
    if ./check-dev-api.sh api-gateway > "$backup/readiness.log" 2>&1; then ready=true; break; fi
    sleep 3
done
cat "$backup/readiness.log"
"$ready"
for domain in "${domains[@]}"; do
    header=$(curl -fsS --max-time 15 -D - -o /dev/null "$public_base/docs/$domain" | tr -d '\r')
    grep -iqx "X-ERP-$domain-Slot: blue" <<<"$header"
    grep -iqx 'X-ERP-Gateway-Slot: blue' <<<"$header"
    ERP_EXPECT_EMPTY_SALES=$empty_sales ./check-dev-api.sh "erp-$domain"
done
router=$("${overlay[@]}" ps -q domain-router)
sales=$("${overlay[@]}" ps -q sales-blue)
./check-dev-api.sh erp-item item-peer erp-item caller "$sales" "$(docker inspect -f '{{.Image}}' "$router")"
touch blue-green/enabled
trap - ERR INT TERM
echo "All blue slots are serving. Pre-migration settings: $backup"
