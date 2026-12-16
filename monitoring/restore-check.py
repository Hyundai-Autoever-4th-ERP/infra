#!/usr/bin/env python3
"""A fixed SSM command for validating only the tagged, private ERP restore."""
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys

DOC = "ERPDevCheckRestoredDb"
OWNER = "Verify only the temporary ERPDevRestoreDrill database"
REGION = "ap-northeast-2"
SQL = r"""
set -eu
export PGSSLMODE=verify-full PGSSLROOTCERT=/rds.pem PGCONNECT_TIMEOUT=4 PGAPPNAME=erp-restore-check
export PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=4000 -c lock_timeout=1000'
while IFS= read -r PGHOST && IFS= read -r PGPORT && IFS= read -r PGDATABASE &&
      IFS= read -r PGUSER && IFS= read -r PGPASSWORD; do
    export PGHOST PGPORT PGDATABASE PGUSER PGPASSWORD
    psql -X -wqAt -v ON_ERROR_STOP=1 <<'SQL'
BEGIN READ ONLY;
SELECT format('SELECT 1 FROM %I.%I LIMIT 1',schemaname,tablename)
FROM pg_catalog.pg_tables
WHERE schemaname='public' AND has_table_privilege(format('%I.%I',schemaname,tablename),'SELECT')
ORDER BY tablename LIMIT 1
\gexec
SELECT CASE WHEN EXISTS (SELECT FROM pg_catalog.pg_tables
 WHERE schemaname='public' AND has_table_privilege(format('%I.%I',schemaname,tablename),'SELECT'))
 THEN 'readable' ELSE 'missing' END;
COMMIT;
SQL
done
"""


def aws(*args):
    data = subprocess.check_output(["aws", *args, "--region", REGION, "--output", "json"],
                                   timeout=30, text=True)
    return json.loads(data) if data.strip() else {}


def validate(month, state, db, tags):
    expected = "erp-dev-restore-" + month
    host = db["Endpoint"]["Address"]
    if not (re.fullmatch(r"20[0-9]{2}(0[1-9]|1[0-2])", month) and state["month"] == month
            and state["phase"] == "checking" and state["arn"] == db["DBInstanceArn"]
            and db["DBInstanceIdentifier"] == expected and db["DBInstanceStatus"] == "available"
            and db["PubliclyAccessible"] is False and db["StorageEncrypted"] is True
            and host.startswith(expected + ".") and host.endswith(".ap-northeast-2.rds.amazonaws.com")
            and tags.get("ManagedBy") == "ERPDevRestoreDrill" and tags.get("DrillMonth") == month
            and re.fullmatch("[a-f0-9]{32}", state["drill_id"]) and tags.get("DrillId") == state["drill_id"]):
        raise ValueError("Unexpected restore target")
    return host


def check(month):
    state = json.loads(aws("ssm", "get-parameter", "--name", "/erp/monitoring/restore-drill")["Parameter"]["Value"])
    db, = aws("rds", "describe-db-instances", "--db-instance-identifier", "erp-dev-restore-" + month)["DBInstances"]
    tags = aws("rds", "list-tags-for-resource", "--resource-name", db["DBInstanceArn"])["TagList"]
    host = validate(month, state, db, {t["Key"]: t["Value"] for t in tags})
    helper = runpy.run_path("/opt/erp/monitoring/db-sessions.py")
    cfg = subprocess.check_output(["docker", "compose", "--env-file", ".env", "--env-file", "deployed.env",
                                   "-f", "compose.dev.yaml", "config", "--format", "json"], timeout=10)
    services = json.loads(cfg)["services"]
    data = ""
    for svc in helper["SERVICES"]:
        env = services["erp-" + svc]["environment"]
        _, _, database, user, password = helper["conn"](env).splitlines()
        data += "\n".join([host, str(db["Endpoint"]["Port"]), database, user, password]) + "\n"
    raw = subprocess.check_output(["docker", "run", "--rm", "-i", "--pull=never", "--read-only",
                                   "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", "65534",
                                   "--log-driver=none", "--memory=64m", "--entrypoint", "sh",
                                   "-v", "/opt/erp/.monitoring/rds.pem:/rds.pem:ro", helper["IMAGE"], "-ec", SQL],
                                  input=data, text=True, stderr=subprocess.DEVNULL, timeout=90)
    if raw.splitlines().count("readable") != len(helper["SERVICES"]):
        raise ValueError("Restore was not readable for every service")
    print("ERP_RESTORE_OK")


def install():
    script = Path(__file__).read_text().split("def install():")[0] + "check(sys.argv[1])"
    doc = {"schemaVersion":"2.2", "description":OWNER,
           "parameters":{"Month":{"type":"String","allowedPattern":"^20[0-9]{2}(0[1-9]|1[0-2])$"}},
           "mainSteps":[{"name":"verifyRestore", "action":"aws:runShellScript",
                         "inputs":{"timeoutSeconds":"240","runCommand":[
                             "set -eu\ncd /opt/erp\npython3 -IB - '{{ Month }}' <<'ERP_PY'\n" + script + "\nERP_PY"]}}]}
    docs = aws("ssm", "list-documents", "--filters", "Key=Name,Values=" + DOC, "Key=Owner,Values=Self")
    if not any(d["Name"] == DOC for d in docs["DocumentIdentifiers"]):
        aws("ssm", "create-document", "--name", DOC, "--document-type", "Command", "--content", json.dumps(doc))
    else:
        current = json.loads(aws("ssm", "get-document", "--name", DOC)["Content"])
        if current != doc:
            raise SystemExit("Existing command differs. Review its version before replacement.")
    print(DOC, "ready")


if __name__ == "__main__":
    arg, = sys.argv[1:]
    if arg == "--install":
        install()
    elif re.fullmatch(r"20[0-9]{2}(0[1-9]|1[0-2])", arg):
        check(arg)
    else:
        sys.exit("Expected YYYYMM")
