#!/bin/sh
# Run once on the dev host before rolling out the Redis-aware Gateway.
set -eu
cd /opt/erp
umask 077
exec 9>.deploy.lock
flock -x 9
test -s .env && test -f deployed.env || exit 1
if [ -e blue-green/transition.json ]; then
    echo "Finish the pending slot transition first" >&2
    exit 1
fi
chmod 600 .env
if ! grep -Eq '^[[:space:]]*(export[[:space:]]+)?GATEWAY_REDIS_PASSWORD[[:space:]]*=' .env; then
    secret=$(openssl rand -hex 32)
    printf '\nGATEWAY_REDIS_PASSWORD=%s\n' "$secret" >> .env
    unset secret
fi
compose() {
    docker compose --env-file .env --env-file deployed.env -f compose.dev.yaml "$@"
}
# Reject reused credentials before replacing a healthy Redis.
compose config --format json | python3 -c '
import json, sys
env = json.load(sys.stdin)["services"]["redis"]["environment"]
if env["GATEWAY_REDIS_PASSWORD"] == env["REDISCLI_AUTH"]:
    sys.exit("Use separate Redis passwords")
'
if [ -f blue-green/enabled ]; then
    docker compose --env-file .env --env-file deployed.env --env-file blue-green/slots.env \
        -f compose.dev.yaml -f compose.blue-green.yaml --profile slots config --quiet
fi
# Keep the existing Redis volume. The first ACL change recreates only Redis.
compose up -d --no-deps --wait --wait-timeout 90 redis
if [ -f blue-green/enabled ]; then
    # Both running slots use this container's namespace. Do not recreate it.
    gateway=$(docker compose --env-file .env --env-file deployed.env --env-file blue-green/slots.env \
        -f compose.dev.yaml -f compose.blue-green.yaml ps -q gateway)
    test -n "$gateway"
    network=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$gateway")_gateway-cache
    if ! docker inspect -f '{{range $n, $_ := .NetworkSettings.Networks}}{{println $n}}{{end}}' "$gateway" | grep -Fxq "$network"; then
        docker network connect "$network" "$gateway"
    fi
fi
compose exec -T redis sh -ec '
    export REDISCLI_AUTH="$GATEWAY_REDIS_PASSWORD"
    redis-cli --user gateway --raw EXISTS blocked:infra-check | grep -Eq "^[01]$"
    redis-cli --user gateway --raw EXISTS refresh:infra-check | grep -q "^NOPERM"
'
