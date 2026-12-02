#!/bin/sh
set -eu
base=https://3.35.239.80
domain=${1#erp-}
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT

check_domain() {
    name=$1
    route=
    case "$name" in
        procurement) route=/api/v1/vendors ;;
        item) route=/api/v1/items ;;
        notification) route=/api/v1/notifications ;;
        auth|inventory|sales) ;;
        *) echo "Unknown domain: $name" >&2; return 1 ;;
    esac
    curl -fsS --max-time 10 "$base/docs/$name" > "$tmp" || return 1
    result=$(python3 - "$tmp" "$name" "$route" <<'PY'
import json
import sys

filename, domain, route = sys.argv[1:]
with open(filename) as source:
    spec = json.load(source)
paths = spec.get("paths")
if not spec.get("openapi") or not isinstance(paths, dict):
    sys.exit(f"{domain}: invalid OpenAPI document")
if not paths:
    print("empty")
elif not route or "get" not in paths.get(route, {}):
    sys.exit(f"{domain}: configure a documented read-only smoke request before deployment")
else:
    print("ready")
PY
) || return 1
    if [ "$result" = empty ]; then
        if [ "$domain" = api-gateway ] && [ "$name" != procurement ]; then
            echo "$name: empty OpenAPI document; business API unverified"
            return 0
        fi
        echo "$name: no deployed API to verify" >&2
        return 1
    fi
    # Optional root-owned file containing a test account's Authorization header.
    header="/opt/erp/smoke-headers/$name"
    set --
    if [ -f "$header" ]; then set -- --header "@$header"; fi
    code=$(curl -sS --max-time 10 "$@" -o "$tmp" -w '%{http_code}' "$base$route?size=1") || return 1
    [ "$code" = 200 ] || { echo "$name: GET $route returned $code" >&2; return 1; }
    python3 - "$tmp" <<'PY' || return 1
import json
import sys
with open(sys.argv[1]) as source:
    body = json.load(source)
if not isinstance(body, dict) or not isinstance(body.get("content"), list):
    sys.exit("Expected a paginated response with a content list")
PY
    echo "$name: GET $route 200, content list verified"
}

if [ "$domain" = api-gateway ]; then
    curl -fsS --max-time 10 "$base/swagger-ui/index.html" > "$tmp"
    grep -q 'swagger-ui-bundle' "$tmp"
    for name in procurement auth item inventory sales notification; do check_domain "$name"; done
else
    check_domain "$domain"
fi
