#!/bin/sh
set -eu
case "$ERP_SERVICE" in
  erp-auth|erp-item|erp-sales|erp-inventory|erp-procurement) domain=${ERP_SERVICE#erp-} ;;
  erp-notification) domain=noti ;;
  *) echo "Unknown ERP service" >&2; exit 1 ;;
esac

tmp=$(mktemp -d)
network=erp-ci-${tmp##*.}
db=$network-db
builder=$network-build
cleanup() {
    docker rm -fv "$network-app" "$builder" "$db" >/dev/null 2>&1 || true
    if [ "$domain" = auth ]; then docker rm -fv "$network-redis" >/dev/null 2>&1 || true; fi
    docker network rm "$network" >/dev/null 2>&1 || true
    rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
docker network create "$network" >/dev/null
docker run -d --name "$db" --network "$network" --network-alias db \
    -e POSTGRES_PASSWORD="$(openssl rand -hex 24)" postgres:17 >/dev/null
ready=false
for attempt in $(seq 1 60); do
    if docker exec "$db" pg_isready -h 127.0.0.1 -U postgres >/dev/null; then ready=true; break; fi
    sleep 1
done
[ "$ready" = true ] || { echo 'PostgreSQL startup timed out' >&2; exit 1; }
user=${domain}_app
database=${domain}_db
password=$(openssl rand -hex 24)
docker exec -i "$db" psql -X -v ON_ERROR_STOP=1 -U postgres <<SQL
CREATE ROLE $user LOGIN PASSWORD '$password';
CREATE DATABASE $database OWNER $user;
REVOKE CONNECT ON DATABASE $database FROM PUBLIC;
SQL
docker run --rm --network "$network" -e PGPASSWORD="$password" postgres:17 \
    psql -X -v ON_ERROR_STOP=1 -h db -U "$user" -d "$database" \
    -c 'select current_database(), current_user'
if [ ! -f gradlew ]; then
    if [ -n "$(git ls-files | grep -Ev '^(Jenkinsfile|README\.md|\.gitignore|\.github/.*|\.githooks/.*|compose\.yaml|db/init\.sql)$' || true)" ]; then
        echo 'Gradle wrapper missing' >&2; exit 1
    fi
    echo 'PostgreSQL connection verified. No application source yet.'
    exit 0
fi
case "$domain" in
    auth|item|noti)
        JWT_SECRET=$(openssl rand -hex 32)
        export JWT_SECRET
        ;;
    *) unset JWT_SECRET ;;
esac
# The auth tests and the restarted application share this build's private Redis.
touch "$tmp/service.env"
if [ "$domain" = auth ]; then
    docker run -d --name "$network-redis" --network "$network" --network-alias redis redis:7 >/dev/null
    ready=false
    for attempt in $(seq 1 60); do
        if [ "$(docker exec "$network-redis" redis-cli ping 2>/dev/null)" = PONG ]; then ready=true; break; fi
        sleep 1
    done
    [ "$ready" = true ] || { echo 'Redis startup timed out' >&2; exit 1; }
    printf '%s\n' SPRING_DATA_REDIS_HOST=redis SPRING_DATA_REDIS_PORT=6379 > "$tmp/service.env"
fi
git archive HEAD > "$tmp/source.tar"
# Only the two long-lived branches retain Gradle downloads across builds.
set --
case "${BRANCH_NAME:-}" in
    main|develop)
        set -- --mount "type=volume,source=gradle-${ERP_SERVICE}-${BRANCH_NAME},target=/gradle-cache" \
            -e GRADLE_USER_HOME=/gradle-cache
        ;;
esac
docker create "$@" --name "$builder" -e JWT_SECRET --env-file "$tmp/service.env" --network "$network" -w /workspace \
    -e SPRING_DATASOURCE_URL="jdbc:postgresql://db:5432/$database" \
    -e SPRING_DATASOURCE_USERNAME="$user" -e SPRING_DATASOURCE_PASSWORD="$password" \
    eclipse-temurin:25-jdk ./gradlew --no-daemon --max-workers=1 clean build >/dev/null
docker cp - "$builder:/workspace" < "$tmp/source.tar"
docker start -a "$builder"
test "$(docker inspect -f '{{.State.ExitCode}}' "$builder")" = 0

# A missing PR base is treated as changed so that shallow checkouts cannot skip validation.
if [ "${CHECK_SQL_RESTART:-false}" != true ]; then
    [ -n "${CHANGE_TARGET:-}" ] || exit 0
    if git diff --quiet "origin/$CHANGE_TARGET...HEAD" -- ':(glob)src/main/resources/**/*.sql'; then exit 0; fi
fi
app=$network-app
restart_db=${domain}_restart
docker exec "$db" createdb -U postgres -O "$user" "$restart_db"
docker cp "$builder:/workspace/build/libs" "$tmp/libs"
for jar in "$tmp"/libs/*.jar; do
    case "$jar" in *-plain.jar) continue ;; esac
    test -f "$jar" && test -z "${bootjar:-}"
    bootjar=$jar
done
docker create --name "$app" -e JWT_SECRET --env-file "$tmp/service.env" --network "$network" \
    -e SERVER_PORT=8080 -e SPRING_DATASOURCE_URL="jdbc:postgresql://db:5432/$restart_db" \
    -e SPRING_DATASOURCE_USERNAME="$user" -e SPRING_DATASOURCE_PASSWORD="$password" \
    eclipse-temurin:25-jdk java -jar /app.jar >/dev/null
docker cp "${bootjar:?No executable jar found}" "$app:/app.jar"
boot() {
    docker start "$app" >/dev/null
    for attempt in $(seq 1 90); do
        if docker exec "$app" bash -c 'exec 3<>/dev/tcp/localhost/8080 && printf "GET /actuator/health HTTP/1.0\r\nHost: localhost\r\n\r\n" >&3 && head -1 <&3 | grep -q " 200 "' 2>/dev/null; then return 0; fi
        [ "$(docker inspect -f '{{.State.Running}}' "$app")" = true ] || break
        sleep 1
    done
    echo "Application did not become healthy during SQL restart check" >&2
    return 1
}
sql() { docker exec -i "$db" psql -XqAt -v ON_ERROR_STOP=1 -U "$user" -d "$restart_db" "$@"; }
snapshot_rows() {
    sql <<'SQL'
SELECT format('SELECT %L, count(*), md5(coalesce(string_agg(md5(to_jsonb(t)::text), '''' ORDER BY md5(to_jsonb(t)::text)), '''')) FROM %I.%I t',
              tablename, schemaname, tablename)
FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename
\gexec
SQL
}
boot
docker stop "$app" >/dev/null
sql -c "CREATE TABLE ci_restart_probe (value text PRIMARY KEY); INSERT INTO ci_restart_probe VALUES ('must survive');"
case "$domain" in
    procurement) sql -c "INSERT INTO vendors (code,name,active) VALUES ('CI-RESTART','CI',true)" ;;
    item) sql -c "INSERT INTO items (sku,name,category,unit,safety_stock,unit_price,active) VALUES ('CI-RESTART','CI','CI','EA',0,1,true)" ;;
    inventory) sql -c "INSERT INTO warehouses (code,name,type,address,active) VALUES ('CI-RESTART','CI','HQ','CI',true)" ;;
    auth) sql -c "INSERT INTO users (employee_number,name,role,tenancy_type,tenancy_code,status,created_at,password_hash) SELECT 'CI-RESTART','CI',role,tenancy_type,tenancy_code,status,created_at,password_hash FROM users LIMIT 1" ;;
    noti) sql -c "INSERT INTO notifications (event_id,recipient_employee_number,event_type,summary,body,source_type,source_reference,created_at) VALUES ('CI-RESTART','CI','CI','CI','CI','CI','CI',now())" ;;
esac
snapshot_rows > "$tmp/before"
boot
docker stop "$app" >/dev/null
snapshot_rows > "$tmp/after"
cmp "$tmp/before" "$tmp/after" || { echo 'Restart changed existing rows or seed data' >&2; exit 1; }
echo 'SQL restart: both boots healthy and persisted rows match'
