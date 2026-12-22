#!/bin/sh
set -eu

image=mcr.microsoft.com/playwright:v1.56.1-noble

check_release() {
    # Keep the preflight container independent of the Swagger login credentials.
    docker run --rm -i --init "$image" node - < ci/gateway/check-cors.cjs || return $?
    docker run --rm -i --init --shm-size=256m \
        -e HQ_STAFF_EMPLOYEE_NUMBER -e HQ_STAFF_PASSWORD -e ERP_SWAGGER_ROLLBACK="${1:-false}" \
        "$image" sh -ec 'cd /tmp && npm install --ignore-scripts --no-audit --no-fund playwright@1.56.1 >/dev/null && node -' \
        < ci/gateway/check-swagger.cjs
}

gateway() {
    (cd source && ERP_SERVICE=api-gateway sh ../resources/erp/deploy-dev.sh "$1")
}

if check_release; then
    gateway verify
else
    status=$?
    if [ "$status" -eq 42 ]; then
        gateway rollback
        check_release true
    else
        echo 'Gateway verification incomplete. Check the logs and rerun RECHECK_GATEWAY.' >&2
    fi
    exit "$status"
fi
