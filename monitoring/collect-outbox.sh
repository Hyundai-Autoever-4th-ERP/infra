#!/bin/sh
# Run only the fixed read-only queries. No raw DB output is exposed as metrics.
set -eu
cd "$(dirname "$0")"
metrics=${METRICS_DIR:-/metrics}
umask 022

collect() {
    service=$1
    url=$2
    export PGUSER=$3 PGPASSWORD=$4
    authority=${url#jdbc:postgresql://}
    authority=${authority%%/*}
    export PGHOST=${authority%%:*}
    export PGPORT=${authority#*:}
    if [ "$PGHOST" = "$PGPORT" ]; then PGPORT=5432; fi
    db=${url%%\?*}
    export PGDATABASE=${db##*/}
    case "$PGHOST" in ''|*[!A-Za-z0-9.-]*) return 1;; esac
    case "$PGPORT" in ''|*[!0-9]*) return 1;; esac
    case "$PGDATABASE" in ''|*[!a-zA-Z0-9_]*) return 1;; esac
    case "$service" in notification) receiver=true;; *) receiver=false;; esac
    line=$(timeout 8 psql -X -wqAt -F ' ' -v ON_ERROR_STOP=1 -v notification="$receiver" -f outbox.sql 2>/dev/null) || return 1
    label="{service=\"$service\"}"
    if [ "$line" = unconfigured ]; then
        printf 'erp_outbox_source_ready%s 0\n' "$label"
        return
    fi
    case "$line" in ''|*[!0-9\ ]*) return 1;; esac
    if [ "$receiver" = true ]; then
        case "$line" in *' '*) return 1;; esac
        printf 'erp_notification_delivery_failed %s\n' "$line"
        return
    fi
    set -- $line
    [ "$#" = 5 ] && [ "$5" = 0 ] || return 1
    printf 'erp_outbox_source_ready%s 1\n' "$label"
    printf 'erp_outbox_pending%s %s\n' "$label" "$1"
    printf 'erp_outbox_oldest_pending_seconds%s %s\n' "$label" "$2"
    printf 'erp_outbox_retrying%s %s\n' "$label" "$3"
    printf 'erp_outbox_failed%s %s\n' "$label" "$4"
}

check() {
    if collect "$@"; then ok=1; else ok=0; echo "$1: aggregate query failed or unsupported Outbox schema" >&2; fi
    printf 'erp_outbox_scrape_success{service="%s"} %s\n' "$1" "$ok"
}

export PGCONNECT_TIMEOUT=3 PGAPPNAME=erp-outbox-monitor
export PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=3000'
while :; do
    {
        check procurement "$PROCUREMENT_DB_URL" procurement_app "$PROCUREMENT_DB_PASSWORD"
        check sales "$SALES_DB_URL" sales_app "$SALES_DB_PASSWORD"
        check inventory "$INVENTORY_DB_URL" inventory_app "$INVENTORY_DB_PASSWORD"
        check notification "$NOTIFICATION_DB_URL" noti_app "$NOTIFICATION_DB_PASSWORD"
        printf 'erp_outbox_last_scan_timestamp_seconds %s\n' "$(date +%s)"
    } > "$metrics/scan.tmp"
    mv "$metrics/scan.tmp" "$metrics/outbox.prom"
    if [ "${ONCE:-0}" = 1 ]; then break; fi
    sleep 30
done
