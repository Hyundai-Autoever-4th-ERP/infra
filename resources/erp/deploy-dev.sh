#!/bin/sh
set -eu
: "${AWS_REGION:?}" "${DEV_ECR_REGISTRY:?}" "${DEV_INSTANCE_ID:?}"
aws_cli() {
    if command -v aws >/dev/null 2>&1; then aws "$@"; else
        docker run --rm --network host -e AWS_MAX_ATTEMPTS public.ecr.aws/aws-cli/aws-cli:2.31.0 "$@"
    fi
}
record_ssm() {
    if [ -n "${ERP_DEV_RECORD:-}" ]; then
        printf '%s %s %s %s\n' "$1" "${ERP_DEV_ORIGINAL_BUILD:?}" "$2" "$digest" > "$ERP_DEV_RECORD.tmp"
        mv "$ERP_DEV_RECORD.tmp" "$ERP_DEV_RECORD"
    fi
}
case "${ERP_SERVICE:?}" in
    api-gateway|erp-auth|erp-item|erp-inventory|erp-procurement|erp-sales|erp-notification) ;;
    *) echo "Unknown service: $ERP_SERVICE" >&2; exit 1 ;;
esac
operation=${1:-deploy}
parameters="service=$ERP_SERVICE"
case "$operation" in
reconcile)
    : "${ERP_DEV_RECORD:?Reconcile requires a locked deployment record}"
    id=${2:?Missing command ID}
    digest=${3:?Missing image digest}
    ;;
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
        artifact=${ERP_ARTIFACT_DIR:?Missing tested JAR directory}
        test "$(cat "$artifact/revision")" = "$(git rev-parse HEAD)" || {
            echo 'Tested revision does not match deployment' >&2
            exit 1
        }
        (cd "$artifact" && sha256sum -c app.sha256)
        docker build -t "$image" -f - "$artifact" <<'DOCKERFILE'
FROM eclipse-temurin:25-jre
WORKDIR /app
COPY app.jar app.jar
USER 10001
ENTRYPOINT ["java", "-jar", "app.jar"]
DOCKERFILE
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
if [ "$operation" != reconcile ]; then
    parameters="$parameters,digest=$digest"
    if [ "$operation" = pending ] || [ "$ERP_SERVICE" = api-gateway ]; then
        parameters="$parameters,operation=$operation,release=$release"
    fi
    # A lost submission response (or an interrupted process) cannot prove that SSM rejected the request.
    record_ssm unconfirmed -
    id=$(AWS_MAX_ATTEMPTS=1 aws_cli ssm send-command --region "$AWS_REGION" --instance-ids "$DEV_INSTANCE_ID" --document-name ERP-DeployServiceDev --parameters "$parameters" --query 'Command.CommandId' --output text)
    case "$id" in ""|None|null) echo "SSM returned no command ID" >&2; exit 1 ;; esac
    record_ssm unconfirmed "$id"
    echo "Submitted SSM command $id for $ERP_SERVICE"
fi
for attempt in $(seq 1 90); do
    if ! status=$(aws_cli ssm list-command-invocations --region "$AWS_REGION" --command-id "$id" --instance-id "$DEV_INSTANCE_ID" --query 'CommandInvocations[0].Status' --output text); then
        echo "Status unknown for SSM $id; no terminal result received" >&2
        exit 1
    fi
    case "$status" in
        Success)
            if ! output=$(aws_cli ssm list-command-invocations --region "$AWS_REGION" --command-id "$id" --details --query 'CommandInvocations[0].CommandPlugins[0].Output' --output text); then
                [ -n "${ERP_DEV_RECORD:-}" ] || exit 1
                output="SSM command $id succeeded; detailed output unavailable"
            fi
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
            record_ssm success "$id"
            echo "$operation completed: $ERP_SERVICE $(git rev-parse HEAD) $digest"
            exit 0 ;;
        None|Pending|InProgress|Delayed|Cancelling) sleep 5 ;;
        Failed|Cancelled|TimedOut)
            record_ssm failed "$id"
            echo "SSM $id: $status" >&2
            aws_cli ssm list-command-invocations --region "$AWS_REGION" --command-id "$id" --details --query 'CommandInvocations[0].CommandPlugins[0].Output' --output text >&2
            exit 1 ;;
        *) echo "Unrecognized SSM status for $id: $status" >&2; exit 1 ;;
    esac
done
echo "Polling ended before SSM $id reached a terminal state" >&2
exit 1
