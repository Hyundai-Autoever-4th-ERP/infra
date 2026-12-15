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
