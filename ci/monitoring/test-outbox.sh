#!/bin/sh
# Test the real collector against isolated databases with no network or host mounts.
set -eu
cd "$(dirname "$0")/../../monitoring/collectors"
image=postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf
db=$(docker run -d --rm --network none --tmpfs /var/lib/postgresql/data -e POSTGRES_PASSWORD=fixture "$image")
trap 'docker rm -f "$db" >/dev/null' EXIT
COPYFILE_DISABLE=1 tar --format=ustar -cf - collect-outbox.sh outbox.sql | docker exec -i "$db" tar -C /tmp -xf -
# The image temporarily starts a socket-only server during initialization.
attempts=30
until docker exec "$db" pg_isready -q -h 127.0.0.1 -U postgres; do
    attempts=$((attempts - 1))
    [ "$attempts" -gt 0 ] || { echo 'Postgres startup failed' >&2; exit 1; }
    sleep 1
done
sql() {
    docker exec -i "$db" psql -Xq -U postgres -v ON_ERROR_STOP=1
}
scan() {
    metrics=$(docker exec -e ONCE=1 -e METRICS_DIR=/tmp \
        -e PROCUREMENT_DB_URL=jdbc:postgresql://127.0.0.1:5432/procurement -e PROCUREMENT_DB_PASSWORD=fixture \
        -e SALES_DB_URL=jdbc:postgresql://127.0.0.1/sales -e SALES_DB_PASSWORD=fixture \
        -e INVENTORY_DB_URL=jdbc:postgresql://127.0.0.1/inventory -e INVENTORY_DB_PASSWORD=fixture \
        -e NOTIFICATION_DB_URL=jdbc:postgresql://127.0.0.1/notification -e NOTIFICATION_DB_PASSWORD=fixture \
        "$db" sh -ec 'sh /tmp/collect-outbox.sh; cat /tmp/outbox.prom')
    expect 'erp_outbox_scrape_success{service="notification"} 1'
    expect "erp_notification_delivery_failed $1"
}
expect() {
    echo "$metrics" | grep -Fqx "$1" || { echo "Expected $1, got: $metrics" >&2; exit 1; }
}
no_pending() {
    if echo "$metrics" | grep -q '^erp_outbox_pending'; then
        echo 'An unavailable source must not report a queue depth' >&2
        exit 1
    fi
}

sql <<'SQL'
CREATE ROLE procurement_app LOGIN PASSWORD 'fixture';
CREATE ROLE sales_app LOGIN PASSWORD 'fixture';
CREATE DATABASE sales OWNER sales_app;
CREATE ROLE inventory_app LOGIN PASSWORD 'fixture';
CREATE ROLE noti_app LOGIN PASSWORD 'fixture';
CREATE DATABASE procurement;
CREATE DATABASE inventory;
CREATE DATABASE notification;
\connect notification
CREATE TABLE notification_deliveries (channel text, delivery_status text);
GRANT SELECT ON notification_deliveries TO noti_app;
INSERT INTO notification_deliveries VALUES ('INAPP', 'FAILED'), ('INAPP', 'SENT'), ('EMAIL', 'FAILED');
SQL
scan 1
for service in procurement inventory sales; do
    expect "erp_outbox_source_ready{service=\"$service\"} 0"
    expect "erp_outbox_scrape_success{service=\"$service\"} 1"
done
no_pending

sql <<'SQL'
\connect procurement
CREATE TABLE notification_outbox (status text, created_at timestamptz, attempt_count int);
GRANT SELECT ON notification_outbox TO procurement_app;
INSERT INTO notification_outbox VALUES
    ('PENDING', now(), 0), ('PENDING', now(), 1), ('RETRY', now() - interval '10 minutes', 2),
    ('FAILED', now() - interval '1 day', 3), ('SENT', now() - interval '2 days', 1);
\connect sales
CREATE TABLE notification_outbox (status text, created_at timestamptz, attempt_count int);
GRANT SELECT ON notification_outbox TO sales_app;
INSERT INTO notification_outbox VALUES ('SENT', now(), 1);
\connect inventory
CREATE TABLE events (state text, created_at timestamptz, attempts int);
CREATE VIEW erp_outbox_monitor AS SELECT state AS status, created_at, attempts AS attempt_count FROM events;
GRANT SELECT ON erp_outbox_monitor TO inventory_app;
INSERT INTO events VALUES ('PROCESSING', now(), 1);
SQL
scan 1
for service in procurement inventory sales; do
    expect "erp_outbox_scrape_success{service=\"$service\"} 1"
    expect "erp_outbox_source_ready{service=\"$service\"} 1"
done
expect 'erp_outbox_pending{service="procurement"} 3'
expect 'erp_outbox_retrying{service="procurement"} 2'
expect 'erp_outbox_failed{service="procurement"} 1'
expect 'erp_outbox_pending{service="inventory"} 1'
age=$(echo "$metrics" | sed -n 's/^erp_outbox_oldest_pending_seconds{service="procurement"} //p')
[ "$age" -ge 600 ] && [ "$age" -lt 660 ] || { echo "Unexpected oldest age: $age" >&2; exit 1; }

sql <<'SQL'
\connect procurement
UPDATE notification_outbox SET status='SENT';
\connect inventory
UPDATE events SET state='PUBLISHED';
\connect notification
UPDATE notification_deliveries SET delivery_status='SENT' WHERE channel='INAPP';
SQL
scan 0
for service in procurement inventory sales; do
    for metric in pending oldest_pending_seconds retrying failed; do
        expect "erp_outbox_$metric{service=\"$service\"} 0"
    done
done

# Unsupported schema and unknown state must fail independently of the receiver.
sql <<'SQL'
\connect procurement
ALTER TABLE notification_outbox RENAME TO custom_outbox;
\connect inventory
UPDATE events SET state='UNKNOWN';
\connect sales
UPDATE notification_outbox SET status='UNKNOWN';
SQL
echo 'Expecting unsupported Outbox errors for procurement, inventory and sales'
scan 0
for service in procurement inventory sales; do
    expect "erp_outbox_scrape_success{service=\"$service\"} 0"
done
no_pending
echo 'Outbox collector checks passed'
