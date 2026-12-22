#!/bin/sh
# Install just the Grafana virtual host on the existing development Nginx.
set -eu
cd "$(dirname "$0")"
host=cog-monitor.duckdns.org
conf=/etc/nginx/conf.d/zz-cog-monitor.conf
cert=/etc/letsencrypt/live/$host
webroot=/var/www/erp-acme
exec 9>/opt/erp/.deploy.lock
flock -n 9 || { echo 'A deployment is in progress' >&2; exit 1; }
systemctl is-active --quiet erp-cert-renew.timer
test -x /usr/local/sbin/erp-certbot
test -d "$webroot"
export GRAFANA_PASSWORD_FILE=/opt/erp/.monitoring/grafana-password
test -s "$GRAFANA_PASSWORD_FILE"
docker compose --env-file /opt/erp/.env config -q
python3 - "$host" <<'PY'
import socket
import sys

def addresses(name):
    return {item[4][0] for item in socket.getaddrinfo(name, 443)}

expected = addresses("cog-erp.duckdns.org")
if len(expected) != 1 or addresses(sys.argv[1]) != expected:
    sys.exit("Check the monitor DNS record against the development EC2 address")
PY

tmp=$(mktemp -d)
restore=0
cleanup() {
    if [ "$restore" = 1 ]; then
        if [ -f "$tmp/old" ]; then
            install -m 644 "$tmp/old" "$conf"
        else
            rm -f "$conf"
        fi
        nginx -t && systemctl reload nginx
    fi
    rm -rf "$tmp"
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM
if [ -f "$conf" ]; then cp "$conf" "$tmp/old"; fi

apply() {
    cat "$@" > "$tmp/new"
    restore=1
    install -m 644 "$tmp/new" "$conf"
    nginx -t
    systemctl reload nginx
}

# Keep an existing HTTPS endpoint up during routine renewals.
if [ ! -s "$cert/fullchain.pem" ] || [ ! -f "$conf" ]; then
    apply nginx-grafana-http.conf
fi
/usr/local/sbin/erp-certbot certonly --non-interactive --keep-until-expiring \
    --cert-name "$host" --webroot -w "$webroot" -d "$host"

docker compose --env-file /opt/erp/.env up -d --no-deps grafana
curl -fsS --retry 20 --retry-all-errors --retry-delay 1 --max-time 4 \
    http://127.0.0.1:13000/api/health -o /dev/null
apply nginx-grafana-http.conf nginx-grafana.conf
status() {
    curl -sS --resolve "$host:443:127.0.0.1" --max-time 8 -o /dev/null -w '%{http_code}' "https://$host$1"
}
curl -fsS --resolve "$host:443:127.0.0.1" --retry 4 --retry-all-errors --retry-delay 1 \
    --max-time 8 "https://$host/login" -o /dev/null
test "$(status /login)" = 200
test "$(status /api/dashboards/uid/erp-dev)" = 401
test "$(status /api/v1/query)" = 404
test "$(status /metrics)" = 404
test "$(curl -sS --resolve "$host:80:127.0.0.1" --max-time 8 -o /dev/null \
    -w '%{http_code} %{redirect_url}' "http://$host/login")" = "308 https://$host/login"
restore=0
echo "Grafana HTTPS verified at https://$host/"
