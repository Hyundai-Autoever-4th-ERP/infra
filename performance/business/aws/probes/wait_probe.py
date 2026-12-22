"""Sample only counts and wait categories on the isolated ERP experiment database."""

import json
import os
import re
import time

import psycopg


SQL = """
SELECT backend_type, coalesce(wait_event_type, 'CPU or runnable'),
       coalesce(wait_event, '-'), count(*)
FROM pg_stat_activity
WHERE pid <> pg_backend_pid() AND (state = 'active' OR wait_event_type IN ('Lock', 'IO', 'LWLock'))
GROUP BY 1, 2, 3
"""


def main():
    host = os.environ["PGHOST"]
    if not re.fullmatch(r"erp250-lab-[a-z0-9]+\.[a-z0-9]+\.ap-northeast-2\.rds\.amazonaws\.com", host):
        raise SystemExit("Expected a dedicated test RDS host")
    with psycopg.connect(host=host, dbname="postgres", user="postgres", sslmode="require",
                         autocommit=True, connect_timeout=5) as db:
        db.execute("SET statement_timeout = 2000")
        end = time.monotonic() + 1500
        while time.monotonic() < end:
            started = time.time()
            rows = db.execute(SQL).fetchall()
            print(json.dumps({"at": started, "ms": (time.time() - started) * 1000,
                              "counts": rows}), flush=True)
            time.sleep(0.1 if started % 60 < 3 or started % 60 >= 59 else 1)


if __name__ == "__main__":
    main()
