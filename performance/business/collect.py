import json
import subprocess
import sys
import time
from pathlib import Path


def query(database, stmt):
    return (
        subprocess.check_output(
            [
                "docker",
                "exec",
                "erp250-db-1",
                "psql",
                "-XAt",
                "-U",
                "postgres",
                database + "_db",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                stmt,
            ],
            text=True,
            timeout=10,
        )
        .strip()
        .splitlines()
    )


def snapshot():
    return {
        "time": time.time(),
        "sessions": query(
            "inventory",
            "select datname,state,count(*),count(*) filter(where wait_event_type='Lock') from pg_stat_activity where backend_type='client backend' group by 1,2",
        ),
        "stock": query(
            "inventory",
            "select warehouse_code,sku,current_stock,reserved_stock from stocks where sku like 'LT-%' order by 1,2",
        ),
        "moves": query(
            "inventory",
            "select reference_no,sku,warehouse_code,quantity_change from stock_movements where sku like 'LT-%' order by 1,2,3",
        ),
        "reserved": query(
            "inventory",
            "select reference_no,sku,quantity from reservations join reservation_items on reservation_id=id where status='RESERVED'",
        ),
        "so": query(
            "sales",
            "select so_number,branch_code,status,sku,quantity from sales_orders o join sales_order_lines l on o.id=l.sales_order_id",
        ),
        "po": query(
            "procurement",
            "select po_number,target_warehouse_code,status,sku,quantity from purchase_orders o join purchase_order_lines l on o.id=l.purchase_order_id",
        ),
        "outbox": {
            d: query(
                d,
                "select status,count(*),max(attempt_count) from notification_outbox group by 1",
            )
            for d in ("sales", "procurement", "inventory")
        },
        "inbox": query(
            "notification", "select event_type,count(*) from notifications group by 1"
        ),
    }


if __name__ == "__main__":
    Path(sys.argv[1]).write_text(json.dumps(snapshot()))
