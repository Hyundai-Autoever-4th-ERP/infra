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
touch deployed.env
compose() { docker compose --env-file .env --env-file deployed.env -f compose.dev.yaml "$@"; }
export "$image_key=$image"
compose_service=$service
[ "$service" != api-gateway ] || compose_service=gateway
old_id=$(compose ps -q "$compose_service")
healthy() {
    for attempt in $(seq 1 45); do
        if curl -fsS --max-time 2 "http://127.0.0.1:$port/actuator/health" 2>/dev/null | grep -Eq '"status"[[:space:]]*:[[:space:]]*"UP"'; then return 0; fi
        sleep 2
    done
    return 1
}
record_image() {
    awk -F= -v key="$image_key" '$1 != key' deployed.env > deployed.env.tmp
    printf '%s=%s\n' "$image_key" "$1" >> deployed.env.tmp
    mv deployed.env.tmp deployed.env
}
operation=${3:-deploy}
release=${4:-none}
receipt=.gateway-release
observe() {
    echo "[$service $operation $1]"
    timeout 15 ./observe-dev.sh || echo "Observation incomplete" >&2
}
# Rotate only after acceptance. Rechecking the same digest preserves the prior pin.
pin_accepted() {
    accepted=$(docker image inspect -f '{{.Id}}' "$1")
    current=$(docker image ls --no-trunc -q "erp-rollback/$service:accepted")
    if [ "$accepted" = "$current" ]; then return 0; fi
    previous_id=$current
    if [ -z "$previous_id" ] && [ -n "$2" ] && [ "$2" != - ]; then
        previous_id=$(docker image inspect -f '{{.Id}}' "$2")
    fi
    if [ -n "$previous_id" ] && [ "$previous_id" != "$accepted" ]; then
        docker tag "$previous_id" "erp-rollback/$service:previous"
    fi
    docker tag "$accepted" "erp-rollback/$service:accepted"
}
if [ "$operation" = pending ]; then
    test "$service" = api-gateway
    if [ ! -s "$receipt" ]; then echo "No pending release"; exit 0; fi
    read -r token candidate previous state < "$receipt"
    if [ "$state" = verified ]; then echo "No pending release"; exit 0; fi
    test "$(docker inspect -f '{{.Config.Image}}' "$old_id")" = "$candidate"
    grep -Fxq "$image_key=$candidate" deployed.env
    echo "PENDING ${candidate##*@} $token"
    exit 0
fi
if [ "$operation" = rollback ] || [ "$operation" = verify ]; then
    test "$service" = api-gateway && test "$release" != none || exit 2
    test -s "$receipt" || { echo "No matching release"; exit 1; }
    read -r last_release candidate previous state < "$receipt"
    running=$(docker inspect -f '{{.Config.Image}}' "$old_id")
    if [ "$release" != "$last_release" ] || [ "$image" != "$candidate" ] ||
       [ "$running" != "$candidate" ] || ! grep -Fxq "$image_key=$candidate" deployed.env; then
        echo "Release superseded; skipping rollback" >&2
        exit 1
    fi
    if [ "$operation" = verify ]; then
        pin_accepted "$candidate" "$previous"
        printf '%s %s %s verified\n' "$release" "$candidate" "${previous:--}" > "$receipt.tmp"
        mv "$receipt.tmp" "$receipt"
        echo "Gateway verification recorded"
        exit 0
    fi
    test "$state" != verified || { echo "Release already verified"; exit 1; }
    test "$previous" != - && test -n "$previous" && test "$previous" != "$candidate" || { echo "No distinct previous image"; exit 1; }
    observe before
    trap 'observe after' EXIT
    export "$image_key=$previous"
    compose up -d --no-deps "$compose_service"
    record_image "$previous"
    rm -f "$receipt"
    healthy && /opt/erp/check-dev-api.sh api-gateway || { echo "Restored image failed verification"; exit 1; }
    echo "Restored $previous from $candidate"
    exit 0
fi
test "$operation" = deploy
export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d)
trap 'rm -rf "$DOCKER_CONFIG"; observe after' EXIT
observe before
aws ecr get-login-password --region "${AWS_REGION:?}" > "$DOCKER_CONFIG/password"
docker login --username AWS --password-stdin "$DEV_ECR_REGISTRY" < "$DOCKER_CONFIG/password"
rm "$DOCKER_CONFIG/password"
docker pull --quiet "$image"
old_image=''
if [ -n "$old_id" ]; then
    old_id_image=$(docker inspect -f '{{.Image}}' "$old_id")
    previous_ref=$(docker inspect -f '{{.Config.Image}}' "$old_id")
    case "$previous_ref" in
        *@sha256:*) old_image=$previous_ref ;;
        *) old_image=$(docker image inspect -f '{{range .RepoDigests}}{{println .}}{{end}}' "$old_id_image" | head -n 1) ;;
    esac
    if [ -z "$old_image" ]; then
        old_image="erp-rollback/$service:${old_id_image#sha256:}"
        docker tag "$old_id_image" "$old_image"
    fi
fi
if [ "$service" = api-gateway ]; then rm -f "$receipt"; fi
if compose up -d --no-deps "$compose_service" && healthy && /opt/erp/check-dev-api.sh "$service"; then
    record_image "$image"
    if [ "$service" = api-gateway ] && [ "$release" != none ]; then
        printf '%s %s %s pending\n' "$release" "$image" "${old_image:--}" > "$receipt.tmp"
        mv "$receipt.tmp" "$receipt"
    else
        pin_accepted "$image" "$old_image"
    fi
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
