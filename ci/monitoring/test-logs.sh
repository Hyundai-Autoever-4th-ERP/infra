#!/bin/sh
# One private loopback namespace. No host paths, host ports or Docker socket in CI.
set -eu
cd "$(dirname "$0")/../../monitoring"
sh -n logs/alloy-install.sh
images=$(docker compose -f logs/compose.logs.yaml config --images)
python=python:3.13-alpine@sha256:9ef1a599f863231c3d91e941389bfdc4a2d6070557243d54df1a4e57015b960e
tester=$(docker run -d --network none -v /fixture -v /feed -w /fixture "$python" sleep 300)
cleanup() {
    for id in "${alloy:-}" "${loki:-}" "$tester"; do
        [ -n "$id" ] || continue
        if [ "$1" != 0 ]; then docker logs --tail 10 "$id" >&2 || true; fi
        docker rm -fv "$id" >/dev/null || true
    done
}
trap 'cleanup $?' EXIT
# A restrictive checkout umask must not block Loki and Alloy running as UID 10001.
COPYFILE_DISABLE=1 tar --format=ustar -cf - dashboards/logs.json -C logs alloy-export.py alloy.config loki.yaml | \
    docker exec -i "$tester" sh -ec 'tar -xf -; chmod 644 alloy.config loki.yaml'
docker exec -i "$tester" python - <<'PY'
from pathlib import Path
# Exercise the actual collector against a synthetic docker CLI.
stub = Path('/usr/bin/docker')
stub.write_text("""#!/bin/sh
case "$1" in
ps) printf '%s\\n' erp-dev-gateway-green-1 erp-dev-item-blue-1 erp-dev-redis-1 erp-dev-auth-green-1 ;;
logs)
  stamp=$(date -u +%Y-%m-%dT%H:%M:%S.123456789Z)
  case "$*" in
  *gateway-green-1)
    msg="$stamp 2026-12-12T00:02:03Z  INFO 1 --- [gw] e.g.RequestTraceFilter : requestId=0123456789abcdef0123456789abcdef method=GET route=item status=503 durationMs=42 authUs=700 upstreamUs=41000"
    echo "$msg"
    echo "$msg SECRET"
    echo "$msg" | sed 's/route=item/route=SECRET/'
    ;;
  *item-blue-1)
    echo "$stamp 2026-12-12T00:02:03Z  WARN 1 --- [item] SECRET" >&2
    echo "$stamp Caused by: org.postgresql.util.PSQLException: SECRET"
    echo "$stamp Caused by: erp.CustomSECRET: SECRET"
    echo "$stamp Authorization: Bearer SECRET"
    ;;
  *auth-green-1) echo 'SECRET' >&2; exit 1 ;;
  *) exit 2 ;;
  esac ;;
esac
""")
stub.chmod(0o755)
import runpy, time, json
app = runpy.run_path("alloy-export.py")
many = [dict(timestamp=i, status=200) for i in range(app["MAX_EVENTS"])]
many.insert(0,dict(timestamp=-1, status=503))
limited = app["prioritize"](many)
assert len(limited)==app["MAX_EVENTS"] and limited[0]["status"]==503 and limited[1]["timestamp"]==1
feed = Path('/feed')
end = int(time.time())
app['export'](feed, end)
app['export'](feed, end)
rows, = feed.glob("*.ndjson")
data = rows.read_text()
assert "SECRET" not in data
rows = list(map(json.loads, data.splitlines()))
assert len(rows) == 4 and rows[-1]['errors'] == 1 and rows[-1]['containers'] == 3
assert {r['kind'] for r in rows} == {"message", "request", "exception", "scan"}
rotation = Path("/tmp/rotation")
rotation.mkdir()
app["export"].__globals__["CHUNK_BYTES"] = 10
for i in range(6):
    app["export"](rotation, end+i)
assert len(list(rotation.glob("*.ndjson"))) == 4
PY
loki=$(docker run -d --network "container:$tester" --volumes-from "$tester:ro" \
    --read-only --cap-drop ALL --user 10001:10001 --tmpfs /tmp:size=16m \
    --tmpfs /loki:uid=10001,gid=10001 --memory 320m -e GOMEMLIMIT=230MiB -e GOMAXPROCS=2 \
    "$(echo "$images" | grep '^grafana/loki:')" -config.file=/fixture/loki.yaml)
alloy=$(docker run -d --network "container:$tester" --volumes-from "$tester:ro" \
    --read-only --cap-drop ALL --user 10001:10001 --tmpfs /tmp:size=16m \
    --tmpfs /state:uid=10001,gid=10001 --memory 160m -e GOMEMLIMIT=108MiB -e GOMAXPROCS=2 \
    "$(echo "$images" | grep '^grafana/alloy:')" run --disable-reporting \
    --server.http.listen-addr=127.0.0.1:12345 --server.http.enable-pprof=false \
    --server.http.disable-support-bundle --storage.path=/state /fixture/alloy.config)
docker exec -i "$tester" python - <<'PY'
import json, time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

base = "http://127.0.0.1:13100"
def query(expr, kind="range"):
    path = "/loki/api/v1/query" + ("_range" if kind == "range" else "")
    with urlopen(base + path + "?" + urlencode({"query":expr}), timeout=5) as r:
        return json.load(r)["data"]["result"]
for attempt in range(45):
    try:
        urlopen(base + "/ready", timeout=2).close()
        urlopen("http://127.0.0.1:12345/-/ready", timeout=2).close()
        events = query('{job="erp"}')
        if len(events)==4:
            break
    except OSError:
        pass
    time.sleep(1)
else:
    raise SystemExit("Timed out waiting for safe ERP events")
for event in events:
    assert "SECRET" not in str(event)
    assert {"filename","requestId","status","durationMs"}.isdisjoint(event["stream"])
for panel in json.loads(Path("dashboards/logs.json").read_text())["panels"]:
    for target in panel.get("targets",[]):
        expr = target["expr"].replace("${requestId}", "0123456789abcdef0123456789abcdef").replace("${service:regex}", "item")
        result = query(expr,target["queryType"])
        assert result,expr
        if 'kind="request"' in expr:
            assert "503 · GET item · 42 ms · green" in str(result)
        if 'kind=~"message|exception"' in expr:
            assert "PSQLException" in str(result)
for filename in ("tcp","tcp6","udp","udp6"):
    for row in Path("/proc/net/"+filename).read_text().splitlines()[1:]:
        _, local, _, state, *_ = row.split()
        if state == "0A" or filename.startswith("udp"):
            assert local.startswith("0100007F:"), (filename,local)
print("ERP diagnostics allowlist, Alloy → Loki, dashboard queries and loopback-only listeners OK")
PY
