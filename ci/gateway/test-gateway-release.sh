#!/bin/sh
set -eu

root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
mkdir -p "$root/ci/gateway" "$root/source" "$root/resources/erp"
cp ci/gateway/check-gateway-release.sh "$root/ci/gateway/"
cd "$root"
export PATH="$root:$PATH" LOG="$root/log"
echo cors > ci/gateway/check-cors.cjs
echo swagger > ci/gateway/check-swagger.cjs
cat > docker <<'DOCKER'
#!/bin/sh
set -eu
read -r probe
case "$probe $*" in
    "cors "*HQ_STAFF*) exit 99 ;;
    "cors "*'node -') status=$CORS ;;
    "swagger "*ERP_SWAGGER_ROLLBACK=true*) status=0 ;;
    "swagger "*ERP_SWAGGER_ROLLBACK=false*) status=$SWAGGER ;;
    *) exit 98 ;;
esac
echo "$probe" >> "$LOG"
if grep -q rollback "$LOG"; then exit 0; fi
exit "$status"
DOCKER
chmod +x docker
cat > resources/erp/deploy-dev.sh <<'DEPLOY'
set -eu
test "$ERP_SERVICE" = api-gateway
echo "$1" >> "$LOG"
exit "$DEPLOY"
DEPLOY

check() {
    : > "$LOG"
    result=0
    CORS=$1 SWAGGER=$2 DEPLOY=$3 sh ci/gateway/check-gateway-release.sh || result=$?
    calls=$(tr '\n' ' ' < "$LOG")
    if [ "$result" != "$4" ] || [ "$calls" != "$5 " ]; then
        echo "unexpected status=$result sequence=$calls" >&2
        exit 1
    fi
}

check 0 0 0 0 'cors swagger verify'
check 1 0 0 1 'cors'
check 0 1 0 1 'cors swagger'
check 42 0 0 42 'cors rollback cors swagger'
check 0 42 0 42 'cors swagger rollback cors swagger'
check 0 0 1 1 'cors swagger verify'
check 42 0 1 1 'cors rollback'
echo 'Gateway release checks passed'
