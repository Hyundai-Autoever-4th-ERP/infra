"""Enable authenticated scraping in a private test stack only."""

from pathlib import Path
import json
import secrets
import os

os.umask(0o077)
p = Path("compose.json")
cfg = json.loads(p.read_text())
assert cfg["name"] == "erp250"
key = secrets.token_hex(32)
Path("metrics-token").write_text(key)
gateway = cfg["services"]["gateway"]["environment"]
gateway["SPRING_APPLICATION_JSON"] = json.dumps({"management.metrics.distribution.percentiles-histogram.erp.gateway.stage": True})
for name in ("erp-item", "erp-notification"):
    cfg["services"][name]["environment"].update(
        ERP_METRICS_KEY=key,
        MANAGEMENT_ENDPOINTS_WEB_EXPOSURE_INCLUDE="health,prometheus",
        SPRING_APPLICATION_JSON=json.dumps(
            {
                "management.metrics.distribution.percentiles-histogram.http.server.requests": True,
                "management.metrics.distribution.percentiles-histogram.hikaricp.connections.acquire": True,
            }
        ),
    )
cfg["services"]["erp-notification"]["environment"]["NOTIFICATION_STREAM_SECONDS"] = (
    "120"
)
p.write_text(json.dumps(cfg))
