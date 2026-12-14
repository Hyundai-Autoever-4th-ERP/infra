#!/bin/sh
set -eu
: "${AWS_REGION:?}" "${DEV_ECR_REGISTRY:?}" "${DEV_INSTANCE_ID:?}"
aws_cli() {
    if command -v aws >/dev/null 2>&1; then aws "$@"; else
        docker run --rm --network host public.ecr.aws/aws-cli/aws-cli:2.31.0 "$@"
    fi
}
case "${ERP_SERVICE:?}" in
    api-gateway|erp-auth|erp-item|erp-inventory|erp-procurement|erp-sales|erp-notification) ;;
    *) echo "Unknown service: $ERP_SERVICE" >&2; exit 1 ;;
esac
operation=${1:-deploy}
parameters="service=$ERP_SERVICE"
case "$operation" in
pending)
    digest=sha256:$(printf '%064d' 0)
    release=none
    ;;
rollback|verify)
    test "$ERP_SERVICE" = api-gateway
    read -r digest release < ../.gateway-receipt
    ;;
deploy)
    repository="$DEV_ECR_REGISTRY/$ERP_SERVICE"
    tag="${DEV_TAG_PREFIX:-}$(git rev-parse HEAD)-${BUILD_NUMBER:?}"
    image="$repository:$tag"
    export DOCKER_CONFIG
    DOCKER_CONFIG=$(mktemp -d)
    trap 'rm -rf "$DOCKER_CONFIG"; docker image rm "$image" >/dev/null 2>&1 || true' EXIT
    aws_cli ecr get-login-password --region "$AWS_REGION" > "$DOCKER_CONFIG/password"
    docker login --username AWS --password-stdin "${repository%%/*}" < "$DOCKER_CONFIG/password"
    rm "$DOCKER_CONFIG/password"
    if [ "$ERP_SERVICE" = api-gateway ]; then
        docker tag "${LOCAL_IMAGE:?}" "$image"
    else
        docker build -t "$image" .
    fi
    docker push "$image"
    digest=$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$image" |
        awk -F@ -v repo="$repository" '$1 == repo { print $2; exit }')
    printf '%s\n' "$digest" | grep -Eq '^sha256:[0-9a-f]{64}$'
    if [ "$ERP_SERVICE" = api-gateway ]; then
        release=$(tr -d '-' < /proc/sys/kernel/random/uuid)
        printf '%s %s\n' "$digest" "$release" > ../.gateway-receipt
    fi
    ;;
*) exit 2 ;;
esac
parameters="$parameters,digest=$digest"
if [ "$operation" = pending ] || [ "$ERP_SERVICE" = api-gateway ]; then
    parameters="$parameters,operation=$operation,release=$release"
fi
id=$(aws_cli ssm send-command --region "$AWS_REGION" --instance-ids "$DEV_INSTANCE_ID" --document-name ERP-DeployServiceDev --parameters "$parameters" --query 'Command.CommandId' --output text)
for attempt in $(seq 1 90); do
    status=$(aws_cli ssm list-command-invocations --region "$AWS_REGION" --command-id "$id" --instance-id "$DEV_INSTANCE_ID" --query 'CommandInvocations[0].Status' --output text)
    case "$status" in
        Success)
            output=$(aws_cli ssm list-command-invocations --region "$AWS_REGION" --command-id "$id" --details --query 'CommandInvocations[0].CommandPlugins[0].Output' --output text)
            printf '%s\n' "$output"
            if [ "$operation" = pending ] && [ "$ERP_SERVICE" = api-gateway ]; then
                if printf '%s\n' "$output" | grep -Fxq 'No pending release'; then
                    rm -f ../.gateway-receipt
                else
                    receipt=$(printf '%s\n' "$output" | sed -n 's/^PENDING //p')
                    printf '%s\n' "$receipt" | grep -Eq '^sha256:[0-9a-f]{64} [0-9a-f]{32}$'
                    printf '%s\n' "$receipt" > ../.gateway-receipt
                fi
            fi
            echo "$operation completed: $ERP_SERVICE $(git rev-parse HEAD) $digest"
            exit 0 ;;
        None|Pending|InProgress|Delayed) sleep 5 ;;
        *)
            echo "SSM $id: $status" >&2
            aws_cli ssm list-command-invocations --region "$AWS_REGION" --command-id "$id" --details --query 'CommandInvocations[0].CommandPlugins[0].Output' --output text >&2
            exit 1 ;;
    esac
done
echo "SSM $id timed out" >&2
exit 1
