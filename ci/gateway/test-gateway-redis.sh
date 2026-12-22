#!/bin/sh
# Exercise the actual slot network, Redis ACL and Gateway image without a shared DB.
set -eu
GATEWAY_IMAGE=${1:?Gateway image required}
export GATEWAY_IMAGE
version=${2:?Expected v1 or v2}
case "$version" in v1|v2) ;; *) exit 2 ;; esac
tmp=$(mktemp -d)
project=erp-redis-$(openssl rand -hex 6)
compose() {
    docker compose -p "$project" --env-file "$tmp/env" -f compose.dev.yaml \
        -f compose.blue-green.yaml -f "$tmp/test.yaml" --profile slots "$@"
}
cleanup() {
    compose down -v --timeout 2 >/dev/null 2>&1 || echo "Check cleanup of $project" >&2
    rm -rf "$tmp"
}
trap cleanup EXIT
JWT_SECRET="$(openssl rand -hex 16)"
AUTH_REDIS_PASSWORD="$(openssl rand -hex 32)"
GATEWAY_REDIS_PASSWORD="$(openssl rand -hex 32)"
export JWT_SECRET AUTH_REDIS_PASSWORD GATEWAY_REDIS_PASSWORD
export BG_GATEWAY_BLUE="$GATEWAY_IMAGE" BG_GATEWAY_GREEN="$GATEWAY_IMAGE"
for domain in AUTH ITEM PROCUREMENT SALES NOTIFICATION INVENTORY; do
    printf '%s_IMAGE=unused\n%s_DB_URL=unused\n%s_DB_PASSWORD=unused\n' "$domain" "$domain" "$domain"
done > "$tmp/env"
cat > "$tmp/test.yaml" <<'YAML'
services:
  gateway:
    ports: !override ["127.0.0.1::8080", "127.0.0.1::18080"]
  gateway-blue:
    environment: {ITEM_SERVICE_URL: "http://fixture", ERP_REDIS_PROBE_INTERVAL: "1s"}
  gateway-green:
    environment: {ITEM_SERVICE_URL: "http://fixture", ERP_REDIS_PROBE_INTERVAL: "1s"}
  fixture:
    image: nginx@sha256:839a46320b970364a4b36235bc6460ebd59ef390e04aee23c55ade270301fc5c
    entrypoint: [sh, -ec]
    command:
      - |
        echo 'server { listen 80; location / { return 204; } }' > /etc/nginx/conf.d/default.conf
        exec nginx -g 'daemon off;'
YAML
compose up -d --wait redis gateway fixture
compose up -d --no-deps gateway-blue gateway-green
redis() { compose exec -T redis redis-cli --raw "$@"; }
reader() {
    compose exec -T -e REDISCLI_AUTH="$GATEWAY_REDIS_PASSWORD" redis redis-cli --user gateway --raw "$@"
}
test "$(reader EXISTS blocked:probe)" = 0
reader EXISTS refresh:probe | grep -q '^NOPERM'
reader SET blocked:probe 1 | grep -q '^NOPERM'
reader GET blocked:probe | grep -q '^NOPERM'
encode() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
header=$(printf '{"alg":"HS256"}' | encode)
body=$(printf '{"sub":"probe","tokenType":"ACCESS","exp":%s}' "$(($(date +%s)+300))" | encode)
sig=$(printf '%s' "$header.$body" | openssl dgst -sha256 -hmac "$JWT_SECRET" -binary | encode)
printf 'Authorization: Bearer %s.%s.%s\n' "$header" "$body" "$sig" > "$tmp/header"
blue=$(compose port gateway 8080)
green=$(compose port gateway 18080)
check() {
    for addr in "$blue" "$green"; do
        code=$(curl -sS --max-time 5 -H "@$tmp/header" -o "$tmp/body" -w '%{http_code}' "http://$addr/api/v1/items")
        echo "$version $addr expected=$1 got=$code"
        test "$code" = "$1"
        if [ -n "${2:-}" ]; then grep -q "$2" "$tmp/body"; fi
    done
}
wait_ready() {
    attempts=45
    until curl -fs --max-time 3 "http://$1/actuator/health" | grep -q UP; do
        attempts=$((attempts - 1))
        [ "$attempts" -gt 0 ] || { echo "Gateway startup failed on $1" >&2; exit 1; }
        sleep 1
    done
}
check_probe() {
    for addr in "$blue" "$green"; do
        for attempt in $(seq 1 15); do
            if curl -fsS --max-time 3 "http://$addr/actuator/prometheus" > "$tmp/metrics" &&
                grep -Eq "^erp_blocklist_available $1(\.0)?$" "$tmp/metrics"; then break; fi
            if [ "$attempt" = 15 ]; then
                echo "Blocklist probe did not reach $1 on $addr" >&2
                exit 1
            fi
            sleep 1
        done
    done
}
wait_ready "$blue"
wait_ready "$green"
check 204
if [ "$version" = v2 ]; then check_probe 1; fi
test "$(redis SET blocked:probe 1 EX 120)" = OK
test "$(reader EXISTS blocked:probe)" = 1
if [ "$version" = v2 ]; then
    check 403 ACCOUNT_SUSPENDED
    compose restart gateway-green
    wait_ready "$green"
    check 403 ACCOUNT_SUSPENDED
else
    check 204
fi
test "$(redis DEL blocked:probe)" = 1
check 204
compose stop redis
if [ "$version" = v2 ]; then
    check 503 AUTH_UNAVAILABLE
    check_probe 0
    compose start redis
    check_probe 1
    check 204
else
    check 204
fi
