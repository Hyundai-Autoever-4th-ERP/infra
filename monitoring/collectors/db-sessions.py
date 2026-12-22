#!/usr/bin/env python3
"""Sample each DB as its own application role. No pg_monitor grants or query text."""
import json
import os
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urlsplit

SERVICES = ("auth", "inventory", "item", "notification", "procurement", "sales")
IMAGE = "postgres:17@sha256:87c8b42f423b45d5247e6aa8fdb2e7762fec164c68a50fe3eb07e7bfcaf4dbcf"
# Credentials are data on stdin, never shell input, environment in docker inspect, or arguments.
SAMPLE = """
set -eu
export PGSSLMODE=verify-full PGSSLROOTCERT=/rds.pem PGCONNECT_TIMEOUT=3 PGAPPNAME=erp-pool-check
export PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=2500'
while IFS= read -r PGHOST && IFS= read -r PGPORT && IFS= read -r PGDATABASE &&
      IFS= read -r PGUSER && IFS= read -r PGPASSWORD; do
    export PGHOST PGPORT PGDATABASE PGUSER PGPASSWORD
    psql -X -wqAt -v ON_ERROR_STOP=1 <<'SQL'
SELECT count(*) FILTER (WHERE state='active'),count(*) FILTER (WHERE state='idle'),
       count(*) FILTER (WHERE state LIKE 'idle in transaction%'),count(*)
FROM pg_stat_activity WHERE usename=current_user AND datname=current_database()
AND backend_type='client backend' AND pid<>pg_backend_pid() AND application_name<>'erp-outbox-monitor';
SQL
done
"""


def conn(env):
    url = urlsplit(env["SPRING_DATASOURCE_URL"].removeprefix("jdbc:"))
    if url.scheme != "postgresql" or not re.fullmatch(r"[a-z0-9.-]+\.ap-northeast-2\.rds\.amazonaws\.com", url.hostname or ""):
        raise ValueError("Unexpected RDS endpoint")
    fields = (url.hostname, str(url.port or 5432), url.path[1:],
              env["SPRING_DATASOURCE_USERNAME"], env["SPRING_DATASOURCE_PASSWORD"])
    if any(not v or "\n" in v or "\r" in v for v in fields) or not re.fullmatch("[a-z0-9_]+", fields[2]):
        raise ValueError("Invalid database configuration")
    return "\n".join(fields) + "\n"


def metrics(rows):
    if len(rows) != len(SERVICES):
        raise ValueError("Incomplete sample")
    for name, row in zip(SERVICES, rows):
        values = row.split("|")
        if len(values) != 4 or not all(x.isdecimal() for x in values):
            raise ValueError("Invalid counts")
        for state, n in zip(("active", "idle", "transaction", "total"), values):
            yield f'erp_db_sessions{{service="{name}",state="{state}"}} {n}'


def sample():
    cfg = subprocess.check_output(["docker", "compose", "--env-file", ".env", "--env-file", "deployed.env",
                                    "-f", "compose.dev.yaml", "config", "--format", "json"], timeout=8)
    services = json.loads(cfg)["services"]
    data = "".join(conn(services["erp-" + svc]["environment"]) for svc in SERVICES)
    raw = subprocess.check_output(["docker", "run", "-i", "--rm", "--pull=never", "--read-only",
                                   "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", "65534",
                                   "--log-driver=none", "--memory=64m", "--entrypoint", "sh",
                                   "-v", "/opt/erp/.monitoring/rds.pem:/rds.pem:ro", IMAGE, "-ec", SAMPLE],
                                  input=data, timeout=42, stderr=subprocess.DEVNULL, text=True)
    return list(metrics(raw.splitlines()))


if __name__ == "__main__":
    rows = sample()
    rows.append(f"erp_db_sessions_timestamp_seconds {int(time.time())}")
    tmp = Path("/var/lib/erp-metrics/db-sessions.tmp")
    tmp.write_text("\n".join(rows) + "\n")
    os.replace(tmp, tmp.with_suffix(".prom"))
