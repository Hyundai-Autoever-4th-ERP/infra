#!/bin/sh
set -eu
cd /opt/erp
exec 9>.deploy.lock
flock -x 9
service=${1:?Missing service}
case "$service" in
    api-gateway) port=8080; image_key=GATEWAY_IMAGE ;;
    erp-auth) port=8081; image_key=AUTH_IMAGE ;;
    erp-item) port=8082; image_key=ITEM_IMAGE ;;
    erp-inventory) port=8083; image_key=INVENTORY_IMAGE ;;
    erp-procurement) port=8084; image_key=PROCUREMENT_IMAGE ;;
    erp-sales) port=8085; image_key=SALES_IMAGE ;;
    erp-notification) port=8086; image_key=NOTIFICATION_IMAGE ;;
    *) echo "Unknown service: $service" >&2; exit 1 ;;
esac
digest=${2:?Missing digest}
printf '%s\n' "$digest" | grep -Eq '^sha256:[0-9a-f]{64}$'
# Root-owned host configuration. The repository and registry are fixed on this host.
. ./registry.env
image="${DEV_ECR_REGISTRY:?}/$service@$digest"
export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d)
trap 'rm -rf "$DOCKER_CONFIG"' EXIT
aws ecr get-login-password --region "${AWS_REGION:?}" > "$DOCKER_CONFIG/password"
docker login --username AWS --password-stdin "$DEV_ECR_REGISTRY" < "$DOCKER_CONFIG/password"
rm "$DOCKER_CONFIG/password"
docker pull "$image"
touch deployed.env
compose() { docker compose --env-file .env --env-file deployed.env -f compose.dev.yaml "$@"; }
export "$image_key=$image"
compose_service=$service
[ "$service" != api-gateway ] || compose_service=gateway
old_id=$(compose ps -q "$compose_service")
old_image=''
if [ -n "$old_id" ]; then
    old_id_image=$(docker inspect -f '{{.Image}}' "$old_id")
    old_image=$(docker image inspect -f '{{range .RepoDigests}}{{println .}}{{end}}' "$old_id_image" | head -n 1)
    if [ -z "$old_image" ]; then
        old_image="erp-rollback/$service:${old_id_image#sha256:}"
        docker tag "$old_id_image" "$old_image"
    fi
fi
healthy() {
    for attempt in $(seq 1 45); do
        if curl -fsS --max-time 2 "http://127.0.0.1:$port/actuator/health" 2>/dev/null | grep -Eq '"status"[[:space:]]*:[[:space:]]*"UP"'; then return 0; fi
        sleep 2
    done
    return 1
}
if compose up -d --no-deps "$compose_service" && healthy && /opt/erp/check-dev-api.sh "$service"; then
    awk -F= -v key="$image_key" '$1 != key' deployed.env > deployed.env.tmp
    printf '%s=%s\n' "$image_key" "$image" >> deployed.env.tmp
    mv deployed.env.tmp deployed.env
    exit 0
fi
if [ -n "$old_image" ]; then
    export "$image_key=$old_image"
    if compose up -d --no-deps "$compose_service" && healthy; then
        echo "Rollback health UP: $service" >&2
    else
        echo "Rollback failed: $service requires inspection" >&2
    fi
else
    compose stop "$compose_service"
fi
exit 1
