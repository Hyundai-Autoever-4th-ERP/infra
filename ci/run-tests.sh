#!/bin/sh
# Jenkins의 테스트 컨테이너에서 실행한다. 실제 AWS 자원이나 실행 중인 서비스는 필요하지 않다.
set -eu
cd "$(dirname "$0")/.."
node --test ci/gateway/test-cors.cjs
sh ci/gateway/test-gateway-release.sh
for test in ci/*/test-*.py; do
    echo "Running $test"
    case "$test" in
        ci/deploy/test-blue-green.py) python3 -B "$test" RecoveryTest ;;
        *) python3 -B "$test" ;;
    esac
done
python3 -B -m unittest discover -s performance/business
