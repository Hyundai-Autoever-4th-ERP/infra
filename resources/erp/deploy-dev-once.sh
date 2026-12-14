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
export ERP_DEV_RECORD="$record" ERP_DEV_ORIGINAL_BUILD="${BUILD_NUMBER:?}"
if [ -f "$record" ]; then
    read -r outcome build id digest < "$record"
    case "$outcome" in
        unconfirmed)
            if [ -z "$id" ] || [ "$id" = "-" ]; then
                echo "SSM submission unconfirmed for build $build; reconcile the command ID before retrying: $record" >&2
                exit 1
            fi
            echo "Checking existing SSM command $id from build $build"
            export ERP_DEV_ORIGINAL_BUILD="$build"
            exec sh "${ERP_DEV_DEPLOY_SCRIPT:?}" reconcile "$id" "$digest"
            ;;
        started|success|failed) ;;
        *) echo "Unknown deployment record: $record" >&2; exit 1 ;;
    esac
    if [ "${ERP_REDEPLOY_DEV:-false}" != true ]; then
        echo "Skipping development deployment: $ERP_SERVICE $revision already attempted by build $build ($outcome)"
        [ "$outcome" = success ]
        exit
    fi
fi

printf 'started %s\n' "$BUILD_NUMBER" > "$record.tmp"
mv "$record.tmp" "$record"
if sh "${ERP_DEV_DEPLOY_SCRIPT:?}"; then
    exit 0
else
    status=$?
    read -r outcome rest < "$record"
    if [ "$outcome" = started ]; then
        # Build or push failed before the first SSM submission attempt.
        printf 'failed %s\n' "$BUILD_NUMBER" > "$record.tmp"
        mv "$record.tmp" "$record"
    fi
    exit "$status"
fi
