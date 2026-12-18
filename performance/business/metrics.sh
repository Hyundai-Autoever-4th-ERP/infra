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
if test -s metrics-token; then
    cat >>metrics/prom.yml <<'EOF'
- job_name: workload
  metrics_path: /actuator/prometheus
  http_headers:
    X-Metrics-Key:
      files: ['/etc/prometheus/workload.key']
  static_configs:
  - targets: ['erp-item:8082']
    labels: {service: item}
  - targets: ['erp-notification:8086']
    labels: {service: notification}
EOF
    install -m 400 -o 65534 metrics-token metrics/workload.key
    extra=(-v "$PWD/metrics/workload.key:/etc/prometheus/workload.key:ro")
else
    extra=()
fi
chmod 644 metrics/{prom.yml,source.yaml}
docker run -d --name erp250-prom "${extra[@]}" --network erp250_default -v "$PWD/metrics/prom.yml:/etc/prometheus/prometheus.yml:ro" prom/prometheus:v3.5.0
umask 077
openssl rand -hex 24 >metrics/grafana.key
docker run -d --name erp250-grafana --network erp250_default -p 127.0.0.1:18301:3000 -v "$PWD/metrics/source.yaml:/etc/grafana/provisioning/datasources/source.yaml:ro" -e GF_SECURITY_ADMIN_PASSWORD="$(cat metrics/grafana.key)" -e GF_ANALYTICS_REPORTING_ENABLED=false grafana/grafana:12.2.0
