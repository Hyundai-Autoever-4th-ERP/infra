#!/bin/sh
# Render instance-specific files outside Git. No AWS keys or email address are stored here.
set -eu
cd "$(dirname "$0")"
private=/opt/erp/.monitoring
install -d -m 700 "$private"
install -d -o 999 -g 999 -m 755 /var/lib/erp-outbox
account=$(aws sts get-caller-identity --region ap-northeast-2 --query Account --output text)
echo "$account" | grep -Eq '^[0-9]{12}$'
topic="arn:aws:sns:ap-northeast-2:$account:erp-dev-monitoring-alerts"
tmp=$(mktemp -d "$private/setup.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
sed "s|__ERP_SNS_TOPIC_ARN__|$topic|g" alertmanager.yml > "$tmp/alertmanager.yml"
if [ ! -s "$private/rds.pem" ]; then
    curl -fsS --max-time 20 --retry 2 https://truststore.pki.rds.amazonaws.com/ap-northeast-2/ap-northeast-2-bundle.pem -o "$tmp/rds.pem"
    openssl crl2pkcs7 -nocrl -certfile "$tmp/rds.pem" -out /dev/null
    install -m 644 "$tmp/rds.pem" "$private/rds.pem"
fi
install -m 644 "$tmp/alertmanager.yml" "$private/alertmanager.yml"
