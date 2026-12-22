#!/bin/sh
set -eu
wrapper=$(pwd)/resources/erp/deploy-dev-once.sh
export ERP_DEV_DEPLOY_SCRIPT="$(pwd)/resources/erp/deploy-dev.sh"
root=$(mktemp -d)
trap 'rm -rf "$root"' EXIT
cd "$root"
git init -q
git -c user.name=test -c user.email=test@example.com commit --allow-empty -qm fixture
export DEV_INSTANCE_ID=test ERP_SERVICE=erp-item AWS_REGION=test DEV_ECR_REGISTRY=registry.test
export ERP_DEV_DEPLOY_LEDGER="$root/history" BUILD_NUMBER=17
dir="$ERP_DEV_DEPLOY_LEDGER/$DEV_INSTANCE_ID/$ERP_SERVICE"
export ERP_ARTIFACT_DIR="$root/artifact"
mkdir -p "$dir" bin "$ERP_ARTIFACT_DIR"
git rev-parse HEAD > artifact/revision
printf 'tested' > artifact/app.jar
(cd artifact && sha256sum app.jar > app.sha256)
record="$dir/$(git rev-parse HEAD)"
export TEST_DIGEST=sha256:$(printf '%064d' 1)
export PATH="$root/bin:$PATH"
cat > bin/docker <<'MOCK'
#!/bin/sh
echo "$1" >> docker-calls
if [ "$1" = build ]; then
    test "$6" = "$ERP_ARTIFACT_DIR" || exit 1
    cat > runtime.Dockerfile
    grep -Fxq 'COPY app.jar app.jar' runtime.Dockerfile || exit 1
    if grep -q gradlew runtime.Dockerfile; then exit 1; fi
fi
case "$1 $2" in
    'image inspect') echo "$DEV_ECR_REGISTRY/$ERP_SERVICE@$TEST_DIGEST" ;;
    'login --username') cat >/dev/null ;;
esac
MOCK
cat > bin/aws <<'MOCK'
#!/bin/sh
case "$1 $2" in
    'ecr get-login-password') echo fixture ;;
    'ssm send-command')
        test "$AWS_MAX_ATTEMPTS" = 1 || exit 2
        echo sent >> sends
        test ! -f lost-response || exit 1
        echo fixture-id ;;
    'ssm list-command-invocations')
        case " $* " in *' --command-id fixture-id '*) ;; *) exit 2 ;; esac
        case " $* " in *' --details '*) echo details; exit 0 ;; esac
        echo lookup >> lookups
        case "$(cat remote-status)" in offline) exit 1 ;; *) cat remote-status ;; esac ;;
    *) exit 2 ;;
esac
MOCK
printf '#!/bin/sh\nexit 0\n' > bin/sleep
chmod +x bin/*
expect_failure() {
    if sh "$wrapper"; then echo 'Unexpected success' >&2; exit 1; fi
}
echo wrong > artifact/revision
if sh "$ERP_DEV_DEPLOY_SCRIPT"; then exit 1; fi
git rev-parse HEAD > artifact/revision
printf 'changed' > artifact/app.jar
if sh "$ERP_DEV_DEPLOY_SCRIPT"; then exit 1; fi
printf 'tested' > artifact/app.jar
if grep -Eq '^(build|push)$' docker-calls; then exit 1; fi
echo offline > remote-status
expect_failure
grep -Fxq "unconfirmed 17 fixture-id $TEST_DIGEST" "$record"
export BUILD_NUMBER=18 ERP_REDEPLOY_DEV=true
echo InProgress > remote-status
expect_failure
grep -Fxq "unconfirmed 17 fixture-id $TEST_DIGEST" "$record"
echo Success > remote-status
sh "$wrapper"
grep -Fxq "success 17 fixture-id $TEST_DIGEST" "$record"
test "$(wc -l < sends)" -eq 1
test "$(grep -cx push docker-calls)" -eq 1
test "$(wc -l < lookups)" -eq 92
echo 'Lookup interruption, polling timeout, forced retry and success: 1 push, 1 SSM submission'

# A confirmed remote failure ends reconciliation, even if a new deployment was requested.
echo "unconfirmed 17 fixture-id $TEST_DIGEST" > "$record"
echo Failed > remote-status
expect_failure
grep -Fxq "failed 17 fixture-id $TEST_DIGEST" "$record"
test "$(wc -l < sends)" -eq 1

# Even an explicit retry cannot replay a submission that lost its response and ID.
touch lost-response
expect_failure
grep -Fxq "unconfirmed 18 - $TEST_DIGEST" "$record"
expect_failure
test "$(wc -l < sends)" -eq 2

# Old two-column records retain their normal duplicate-build behavior.
export ERP_REDEPLOY_DEV=false
echo 'success 12' > "$record"
sh "$wrapper"
echo 'failed 12' > "$record"
expect_failure
test "$(wc -l < sends)" -eq 2
