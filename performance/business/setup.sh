#!/bin/bash
set -euo pipefail
src=$(cd "$(dirname "$0")" && pwd)
cd "${1:?directory created by stage.sh}"
test -s versions && cmp versions "$src/environment/versions" || exit 2
if docker volume inspect erp250_pg >/dev/null 2>&1 || docker network inspect erp250_default >/dev/null 2>&1; then
    echo "Existing erp250 sandbox. Preserve results and check ownership before reuse." >&2
    exit 2
fi
mkdir cert
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=localhost' \
    -addext 'subjectAltName=DNS:localhost,DNS:web' -keyout cert/key.pem -out cert/server.pem
cp "$src/environment/nginx.conf" .
python3 "$src/environment/sandbox.py"
docker build -t erp250-relay outbox
stack() { docker compose -p erp250 -f compose.json "$@"; }
stack up -d db redis
for _ in {1..90}; do
    if stack exec -T db pg_isready -h 127.0.0.1 -U postgres >/dev/null; then break; fi
    sleep 1
done
test "$(stack exec -T db psql -U postgres auth_db -Atc 'select count(*) from users')" = 250
stack up -d
bash "$src/metrics/metrics.sh"
for name in auth sales inventory item procurement notification; do
    for _ in {1..60}; do
        if docker logs "erp250-erp-$name-1" 2>&1 | grep 'Started .*Application in' >/dev/null; then break; fi
        sleep 2
    done
    docker logs "erp250-erp-$name-1" 2>&1 | grep 'Started .*Application in' || exit 1
done
