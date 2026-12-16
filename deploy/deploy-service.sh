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
pilot=false
if [ -f blue-green/enabled ]; then pilot=true; fi
compose() {
    if "$pilot"; then
        docker compose --env-file .env --env-file deployed.env --env-file blue-green/slots.env \
            -f compose.dev.yaml -f compose.blue-green.yaml "$@"
    else
        docker compose --env-file .env --env-file deployed.env -f compose.dev.yaml "$@"
    fi
}
export "$image_key=$image"
compose_service=$service
[ "$service" != api-gateway ] || compose_service=gateway
old_id=
if ! "$pilot"; then old_id=$(compose ps -q "$compose_service"); fi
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
# All state transitions run under .deploy.lock. Keep the token even after recovery.
save_release() {
    printf '%s %s %s %s %s\n' "$token" "$candidate" "$fallback" "$1" "$starting_id" > "$receipt.tmp"
    mv "$receipt.tmp" "$receipt"
    sync -f "$receipt"
}
load_release() {
    read -r token candidate fallback state starting_id < "$receipt"
    # Older pending receipts stored the preceding container, which could be unverified.
    if [ -z "$starting_id" ] && [ "$state" = pending ]; then
        fallback=$(accepted_ref)
    fi
    starting_id=${starting_id:--}
}
accepted_ref() {
    accepted_id=$(docker image ls --no-trunc -q "erp-rollback/$service:accepted")
    if [ -z "$accepted_id" ]; then echo -; return; fi
    # Resolve the accepted image ID to an immutable Compose reference.
    digests=$(docker image inspect -f '{{range .RepoDigests}}{{println .}}{{end}}' "$accepted_id")
    ref=$(printf '%s\n' "$digests" | awk -F@ -v repo="$DEV_ECR_REGISTRY/$service" '$1 == repo {print; exit}')
    if [ -z "$ref" ]; then
        ref="erp-rollback/$service:${accepted_id#sha256:}"
        docker tag "$accepted_id" "$ref"
    fi
    echo "$ref"
}
live_ref() {
    cid=$(compose ps -q "$compose_service")
    if [ -n "$cid" ]; then docker inspect -f '{{.Config.Image}}' "$cid"; else echo -; fi
}
restore_gateway() {
    save_release restoring
    test "$fallback" != - || { echo "No verified fallback; operator recovery required" >&2; return 1; }
    export "$image_key=$fallback"
    compose up -d --no-deps "$compose_service"
    test "$(live_ref)" = "$fallback"
    record_image "$fallback"
    healthy && ./check-dev-api.sh api-gateway || { echo "Recovery verification pending" >&2; return 1; }
    save_release restored
    echo "Verified restored Gateway: $fallback"
}
gateway_checks() { healthy && ./check-dev-api.sh api-gateway; }

if "$pilot" && [ "$operation" = deploy ] && [ -f blue-green/transition.json ]; then
    echo "Reconcile the outstanding blue-green deployment first" >&2
    exit 1
fi
if "$pilot" && [ "$operation" != deploy ]; then
    python3 ./blue-green.py "$service" "$image" "$operation" "$release"
    exit
fi
if [ "$operation" != deploy ]; then
    test "$service" = api-gateway
    if [ ! -s "$receipt" ]; then
        test "$operation" = pending || exit 1
        echo "No pending release"; exit 0
    fi
    load_release
    if [ "$operation" = pending ]; then
        case "$state" in
            verified|restored) echo "No pending release"; exit 0 ;;
            applying|pending|restoring) ;;
            *) echo "Unknown Gateway state: $state" >&2; exit 1 ;;
        esac
        running=$(live_ref)
        if [ "$state" = restoring ] || [ "$running" != "$candidate" ]; then
            # Only reconcile a container belonging to this transition, or a missing one.
            case "$running" in
                -|"$candidate"|"$fallback"|"$starting_id") ;;
                *) echo "Unexpected live image; preserving recovery record" >&2; exit 1 ;;
            esac
            restore_gateway
            echo "No pending release"; exit 0
        fi
        if ! gateway_checks; then
            restore_gateway
            echo "Candidate failed checks and was restored" >&2; exit 1
        fi
        record_image "$candidate"
        save_release pending
        echo "PENDING ${candidate##*@} $token"; exit 0
    fi
    test "$release" = "$token" && test "$image" = "$candidate" &&
        test "$state" = pending && test "$(live_ref)" = "$candidate" &&
        grep -Fxq "$image_key=$candidate" deployed.env || { echo "Release no longer pending or live" >&2; exit 1; }
    case "$operation" in
        verify)
            pin_accepted "$candidate" "$fallback"
            save_release verified
            echo "Gateway verification recorded" ;;
        rollback)
            observe before
            trap 'observe after' EXIT
            restore_gateway ;;
        *) exit 2 ;;
    esac
    exit 0
fi
# Only new deployments need pull capacity. Recovery must remain possible on a full disk.
check_disk() {
    python3 ./list-old-images.py "$DEV_ECR_REGISTRY" --check-space
}
if [ "$service" = erp-auth ]; then
    # Slot deployment uses --no-deps. Bring up the shared store first.
    check_disk
    compose up -d --wait --wait-timeout 90 redis
    credentials=/opt/erp/smoke-headers/auth-login.json
    if [ ! -r "$credentials" ] || [ ! -s "$credentials" ]; then
        echo "Auth login check requires $credentials (checked before container replacement)" >&2
        exit 1
    fi
    python3 - "$credentials" <<'PYTHON'
import json
import sys
try:
    with open(sys.argv[1]) as source:
        account = json.load(source)
    valid = isinstance(account, dict) and all(
        isinstance(account.get(field), str) and account[field].strip()
        for field in ("employeeNumber", "password")
    )
except (OSError, ValueError):
    valid = False
if not valid:
    sys.exit("Auth login check requires valid account JSON (checked before container replacement)")
PYTHON
fi
export DOCKER_CONFIG
DOCKER_CONFIG=$(mktemp -d)
trap 'rm -rf "$DOCKER_CONFIG"; observe after' EXIT
observe before
check_disk
aws ecr get-login-password --region "${AWS_REGION:?}" > "$DOCKER_CONFIG/password"
docker login --username AWS --password-stdin "$DEV_ECR_REGISTRY" < "$DOCKER_CONFIG/password"
rm "$DOCKER_CONFIG/password"
docker pull --quiet "$image"
if "$pilot"; then
    if [ "$service" = api-gateway ] && [ "$release" = none ]; then
        release=$(tr -d '-' < /proc/sys/kernel/random/uuid)
    fi
    python3 ./blue-green.py "$service" "$image" "$operation" "$release"
    exit
fi
if [ "$service" = api-gateway ]; then
    if [ -s "$receipt" ]; then
        load_release
        case "$state" in
            applying) echo "Recheck interrupted Gateway release first" >&2; exit 1 ;;
            restoring) test "$fallback" = - || { echo "Recheck interrupted Gateway recovery first" >&2; exit 1; } ;;
            verified|restored|pending) ;;
            *) echo "Unknown Gateway state: $state" >&2; exit 1 ;;
        esac
    fi
    token=$release
    if [ "$token" = none ]; then token=$(tr -d '-' < /proc/sys/kernel/random/uuid); fi
    candidate=$image
    fallback=$(accepted_ref)
    starting_id=$(live_ref)
    save_release applying
    if compose up -d --no-deps "$compose_service" && test "$(live_ref)" = "$candidate" && gateway_checks; then
        record_image "$candidate"
        save_release pending
        exit 0
    fi
    restore_gateway
    exit 1
fi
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
if compose up -d --no-deps "$compose_service" && healthy && /opt/erp/check-dev-api.sh "$service"; then
    record_image "$image"
    pin_accepted "$image" "$old_image"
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
