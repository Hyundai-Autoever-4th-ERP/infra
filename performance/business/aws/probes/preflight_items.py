"""Run on the isolated client before starting the browser and k6."""
import argparse
import re
from time import monotonic
from urllib.parse import urlparse

from races import BASE, login, sessions

parser = argparse.ArgumentParser()
parser.add_argument("mode", choices=("cold", "one", "page"))
mode = parser.parse_args().mode
if not re.fullmatch(r"10\.83\.0\.\d+", urlparse(BASE).hostname or "") or not BASE.endswith(":18443/api/"):
    raise SystemExit("Expected the private load-test endpoint")
login(10)
for size in {"cold": [], "one": [1], "page": [1, 20]}[mode]:
    started = monotonic()
    response = sessions[10].get(BASE + "items", params={"page": 0, "size": size},
                                timeout=10, allow_redirects=False)
    data = response.json()["data"]
    if response.status_code != 200 or data["size"] != size or len(data["content"]) != size:
        raise RuntimeError("Missing seeded items")
    print(size, response.headers.get("X-Request-Id"), round((monotonic() - started) * 1000, 2))
