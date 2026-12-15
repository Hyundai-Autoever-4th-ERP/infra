#!/bin/sh
set -eu
cd "$(dirname "$0")/../monitoring"
export GRAFANA_PASSWORD_FILE=/dev/null
docker compose config --quiet
prom=$(docker compose config --images | grep '^prom/prometheus:')
probe=$(docker compose config --images | grep '^prom/blackbox-exporter:')
# The Jenkins agent and Docker daemon do not share the workspace path.
COPYFILE_DISABLE=1 tar -cf - prometheus.yml alerts.yml test-rules.yml | \
    docker run --rm -i --entrypoint /bin/sh -w /tmp "$prom" -ec '
        tar -xf -
        /bin/promtool check config prometheus.yml
        /bin/promtool test rules test-rules.yml
    '
docker run --rm -i "$probe" --config.file=/dev/stdin --config.check < probes.yml

# Validate the virtual host with a disposable certificate, without contacting the CA.
sh -n setup-https.sh
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
openssl req -x509 -nodes -newkey rsa:2048 -days 1 -subj '/CN=cog-monitor.duckdns.org' \
    -out "$tmp/fullchain.pem" -keyout "$tmp/privkey.pem" 2>/dev/null
cat nginx-grafana-http.conf nginx-grafana.conf > "$tmp/monitor.conf"
COPYFILE_DISABLE=1 tar -C "$tmp" -cf - monitor.conf fullchain.pem privkey.pem | \
    docker run --rm -i --entrypoint /bin/sh nginx:stable-alpine@sha256:839a46320b970364a4b36235bc6460ebd59ef390e04aee23c55ade270301fc5c -ec '
        mkdir -p /etc/letsencrypt/live/cog-monitor.duckdns.org
        cd /etc/letsencrypt/live/cog-monitor.duckdns.org
        tar -xf -
        mv monitor.conf /etc/nginx/conf.d/
        nginx -t
    '
