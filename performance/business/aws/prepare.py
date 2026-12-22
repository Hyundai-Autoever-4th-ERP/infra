"""Run in a fresh private child of a staging directory. Export only the files needed per host."""

import ipaddress
import json
import os
import re
import sys
from pathlib import Path

os.umask(0o077)
src = Path(__file__).resolve().parents[1]
ip, db = sys.argv[1:]
if ipaddress.ip_address(ip) not in ipaddress.ip_network(
    "10.83.0.0/24"
) or not re.fullmatch(
    r"erp250-lab-[a-z0-9]+\.[a-z0-9]+\.ap-northeast-2\.rds\.amazonaws\.com", db
):
    raise SystemExit("Expected the stack's AppPrivate and DB outputs")
if Path("compose.json").exists():
    raise SystemExit("Use a fresh staging directory")

config = json.loads(Path("../compose.json").read_text())
del config["services"]["db"], config["volumes"]["pg"]
config["services"]["web"]["ports"] = [ip + ":18443:443"]
config["services"]["gateway"]["environment"]["ERP_FRONTEND_ORIGINS"] = (
    "https://" + ip + ":18443"
)
Path("compose.json").write_text(
    json.dumps(config).replace("//db:5432", "//" + db + ":5432")
)
sql = Path("../init.sql").read_text()
sql = re.sub(
    r"CREATE DATABASE (\w+) OWNER (\w+);",
    r"GRANT \2 TO postgres;\nCREATE DATABASE \1 OWNER \2;",
    sql,
)
Path("init.sql").write_text(sql)
Path(".pgpass").write_text(
    db + ":5432:*:postgres:" + Path("pw").read_text().strip() + "\n"
)
# Client scripts share one working directory. Keep their imports and k6 paths local.
for script in [
    src / "run.py",
    src / "scenarios/races.py",
    src / "scenarios/number_race.py",
    src / "scenarios/business.js",
    src / "scenarios/search.js",
    src / "analysis/collect.py",
    src / "analysis/report.py",
]:
    f = script.name
    s = script.read_text().replace("localhost:18443", ip + ":18443")
    # Replace the Docker psql wrapper only in the three database readers.
    if f in {"races.py", "collect.py", "run.py"}:
        s, n = re.subn(
            r'"docker",\s*(?:"(?:compose|-f|compose.json|exec|-T|db|erp250-db-1)",\s*)+"psql",',
            '"psql", "-h", "' + db + '",',
            s,
        )
        if n != 1:
            raise ValueError(f)
    Path(f).write_text(s)
