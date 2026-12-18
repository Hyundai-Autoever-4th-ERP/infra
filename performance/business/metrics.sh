#!/bin/bash
set -eu
test "$(docker inspect erp250-db-1 --format '{{.Config.Image}}')" = postgres:17-alpine
mkdir -p metrics
cat >metrics/prom.yml <<'EOF'
global:
  scrape_interval: 5s
scrape_configs:
- job_name: gateway
  metrics_path: /actuator/prometheus
  static_configs:
  - targets: ['gateway:8080']
EOF
cat >metrics/source.yaml <<'EOF'
apiVersion: 1
datasources:
- name: Prometheus
  type: prometheus
  uid: erp-prometheus
  url: http://erp250-prom:9090
  access: proxy
  isDefault: true
EOF
chmod 644 metrics/{prom.yml,source.yaml}
docker run -d --name erp250-prom --network erp250_default -v "$PWD/metrics/prom.yml:/etc/prometheus/prometheus.yml:ro" prom/prometheus:v3.5.0
umask 077
openssl rand -hex 24 >metrics/grafana.key
docker run -d --name erp250-grafana --network erp250_default -p 127.0.0.1:18301:3000 -v "$PWD/metrics/source.yaml:/etc/grafana/provisioning/datasources/source.yaml:ro" -e GF_SECURITY_ADMIN_PASSWORD="$(cat metrics/grafana.key)" -e GF_ANALYTICS_REPORTING_ENABLED=false grafana/grafana:12.2.0
