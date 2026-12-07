#!/bin/sh
set -eu
umask 077
revision=$(git rev-parse --verify 'HEAD^{commit}')
ledger="${ERP_DEV_DEPLOY_LEDGER:-/home/jenkins/agent/dev-deploy-history}/${DEV_INSTANCE_ID:?}/${ERP_SERVICE:?}"
# Require an initialized persistent ledger so replacing a volume cannot replay old releases.
if [ ! -d "$ledger" ]; then
    echo "Deployment history missing: $ledger" >&2
    exit 1
fi
exec 9>"$ledger/.lock"
flock -x 9
record="$ledger/$revision"
if [ -f "$record" ] && [ "${ERP_REDEPLOY_DEV:-false}" != true ]; then
    read -r outcome build < "$record"
    echo "Skipping development deployment: $ERP_SERVICE $revision already attempted by build $build ($outcome)"
    # Preserve the failed or unconfirmed release status across duplicate builds.
    [ "$outcome" = success ]
    exit
fi

record_result() {
    printf '%s %s\n' "$1" "${BUILD_NUMBER:?}" > "$record.tmp"
    mv "$record.tmp" "$record"
}

record_result started
if sh "${ERP_DEV_DEPLOY_SCRIPT:?}"; then
    record_result success
else
    status=$?
    record_result failed
    exit "$status"
fi
