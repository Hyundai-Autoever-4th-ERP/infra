"""Generate a standalone loopback-only rehearsal stack from the staged Compose file."""

import json
import os
import secrets
import subprocess
from pathlib import Path

os.umask(0o077)
if Path("compose.json").exists():
    raise SystemExit("Use a new staging directory")


def secret():
    return secrets.token_hex(32)


domains = ["auth", "item", "inventory", "procurement", "sales", "notification"]
publishers = ["sales", "procurement", "inventory"]
env = {
    k: secret() for k in ("AUTH_REDIS_PASSWORD", "GATEWAY_REDIS_PASSWORD", "JWT_SECRET")
}
env["GATEWAY_IMAGE"] = "eclipse-temurin:25-jre"
env["NOTIFICATION_PUBLISHERS"] = ",".join("erp-" + x for x in publishers)
for d in domains:
    env[d.upper() + "_DB_PASSWORD"] = secret()
    env[d.upper() + "_DB_URL"] = "jdbc:postgresql://db:5432/" + d + "_db"
cfg = json.loads(
    subprocess.check_output(
        [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-f",
            "compose.dev.yaml",
            "config",
            "--format",
            "json",
        ],
        env={**os.environ, **env},
    )
)
cfg["name"] = "erp250"
for group in ("networks", "volumes"):
    for name, data in cfg[group].items():
        data["name"] = "erp250_" + name
services = cfg["services"]
init = ["CREATE EXTENSION IF NOT EXISTS pgcrypto;"]
for name, svc in list(services.items()):
    svc.pop("ports", None)
    if name == "redis":
        continue
    d = name.removeprefix("erp-")
    svc.update(
        image=env["GATEWAY_IMAGE"],
        command=[
            "java",
            "-Xms64m",
            "-Xmx384m",
            "-XX:ActiveProcessorCount=2",
            "-jar",
            "/app.jar",
        ],
        volumes=["./" + d + ".jar:/app.jar:ro"],
        restart="no",
    )
    if name == "gateway":
        svc["environment"]["ERP_FRONTEND_ORIGINS"] = "https://localhost:18443"
        continue
    e = svc["environment"]
    e["SPRING_SQL_INIT_MODE"] = "never"
    user = e["SPRING_DATASOURCE_USERNAME"]
    init.extend(
        [
            f"CREATE ROLE {user} LOGIN PASSWORD '{e['SPRING_DATASOURCE_PASSWORD']}';",
            f"CREATE DATABASE {d}_db OWNER {user};",
        ]
    )
pw = "Lt!" + secret()[:16]
Path("password").write_text(pw)
for d in domains:
    user = services["erp-" + d]["environment"]["SPRING_DATASOURCE_USERNAME"]
    init.extend(
        [
            f"\\connect {d}_db",
            "CREATE EXTENSION IF NOT EXISTS pgcrypto;",
            f"SET ROLE {user};",
        ]
    )
    for sql in ["schema", "master", "stock-schema"]:
        file = Path("db") / d / (sql + ".sql")
        if file.exists():
            init.append(file.read_text())
    if d == "auth":
        init.extend(
            [
                Path("outbox/recipients.sql").read_text(),
                f"""
DELETE FROM users;
INSERT INTO users(employee_number,name,position,role,tenancy_type,tenancy_code,status,created_at,password_hash,must_change_password)
SELECT 'LT'||lpad(i::text,4,'0'),'부하검증'||i,'TEST',
CASE WHEN i<=10 THEN 'HQ_MANAGER' WHEN i<=50 THEN 'HQ_STAFF' ELSE 'BRANCH_STAFF' END,
CASE WHEN i<=50 THEN 'HQ' ELSE 'BRANCH' END,
CASE WHEN i<=50 THEN 'HQ' WHEN i%2=1 THEN 'WH-BR-001' ELSE 'WH-BR-002' END,
'ACTIVE',now(),(SELECT crypt('{pw}',gen_salt('bf',10))),false FROM generate_series(1,250) i;""",
            ]
        )
    if d == "item":
        init.append(
            "INSERT INTO items(sku,name,category,unit,safety_stock,unit_price,active) SELECT 'LT-'||i,'검증부품'||i,'엔진','EA',0,1200,true FROM generate_series(1,200) i;"
        )
    if d == "inventory":
        init.append(
            "INSERT INTO stocks(sku,warehouse_code,current_stock,reserved_stock,safety_stock) SELECT 'LT-'||i,'WH-HQ-001',CASE WHEN i<=100 THEN 10 ELSE 10000 END,0,0 FROM generate_series(1,200) i;"
        )
    init.append("RESET ROLE;")
Path("init.sql").write_text("\n".join(init))
services["db"] = dict(
    image="postgres:17-alpine",
    environment={"POSTGRES_PASSWORD": secret()},
    volumes=[
        "./init.sql:/docker-entrypoint-initdb.d/01.sql:ro",
        "pg:/var/lib/postgresql/data",
    ],
)
cfg["volumes"]["pg"] = {"name": "erp250_pg"}
for d in publishers:
    e = services["erp-" + d]["environment"]
    key = secret()
    services["erp-notification"]["environment"][
        "NOTIFICATION_" + d.upper() + "_KEY"
    ] = key
    services["relay-" + d] = dict(
        image="erp250-relay",
        network_mode="service:erp-" + d,
        environment=dict(
            DOMAIN=d,
            PGUSER=e["SPRING_DATASOURCE_USERNAME"],
            PGPASSWORD=e["SPRING_DATASOURCE_PASSWORD"],
            DOMAIN_DB_URL=e["SPRING_DATASOURCE_URL"],
            AUTH_DB_URL=env["AUTH_DB_URL"],
            PUBLISHER_KEY=key,
        ),
    )
services["web"] = dict(
    image="nginx:stable-alpine",
    depends_on=["gateway"],
    ports=["127.0.0.1:18443:443"],
    volumes=[
        "./web:/usr/share/nginx/html:ro",
        "./nginx.conf:/etc/nginx/conf.d/default.conf:ro",
        "./cert:/cert:ro",
    ],
)
Path("compose.json").write_text(json.dumps(cfg))
