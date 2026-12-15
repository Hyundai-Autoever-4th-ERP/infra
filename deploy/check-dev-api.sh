#!/bin/sh
set -eu
base=${ERP_SMOKE_BASE:-https://cog-erp.duckdns.org}
domain=${1#erp-}
tmp=$(mktemp)
auth_header=$(mktemp)
candidate=
router=
if [ "${2:-}" = candidate ]; then
    candidate=http://${3:?Missing candidate address}
    router=${4:?Missing router container}
fi

trap 'rm -f "$tmp" "$auth_header"' EXIT

# Curl in a container writes both JSON and status to stdout. Reject every non-200 response.
require_200() {
    python3 - "$tmp" <<'PYTHON'
from pathlib import Path
import sys
file = Path(sys.argv[1])
body, _, code = file.read_bytes().rpartition(b"\n")
if code != b"200":
    sys.exit("Internal API did not return HTTP 200")
file.write_bytes(body)
PYTHON
}

validate_page() {
    python3 - "$tmp" "$1" <<'PYTHON'
import json
import sys
with open(sys.argv[1]) as source:
    body = json.load(source)
domain = sys.argv[2]
if not isinstance(body, dict):
    sys.exit(f"{domain}: expected an object")
# Only older procurement builds return an unwrapped page.
if domain == "procurement" and not {"success", "data", "error"}.intersection(body):
    data = body
else:
    if body.get("success") is not True or "error" not in body or body["error"] is not None:
        sys.exit(f"{domain}: expected success=true and error=null")
    data = body.get("data")
if domain == "inventory":
    if not isinstance(data, list):
        sys.exit("inventory: expected a list at data")
elif not isinstance(data, dict) or not isinstance(data.get("content"), list):
    sys.exit(f"{domain}: expected a list at data.content")
PYTHON
}

login() {
    credentials=${1:-/opt/erp/smoke-headers/auth-login.json}
    if [ ! -s "$credentials" ]; then
        echo "Auth login check requires $credentials" >&2
        return 1
    fi
    if [ -n "$candidate" ] && [ "$domain" = auth ]; then
        docker exec -i "$router" curl -fsS --max-time 10 -w '\n%{http_code}' -H 'Content-Type: application/json' \
            --data-binary @- "$candidate/api/auth/login" < "$credentials" > "$tmp" || return 1
        require_200 || return 1
        code=200
    else
        code=$(curl -sS --max-time 10 -H 'Content-Type: application/json' \
            --data-binary "@$credentials" -o "$tmp" -w '%{http_code}' "$base/api/auth/login") || return 1
    fi
    [ "$code" = 200 ] || { echo "auth: login returned $code" >&2; return 1; }
    python3 - "$tmp" "$credentials" "${2:-}" > "$auth_header" <<'PYTHON' || return 1
import json, sys
with open(sys.argv[1]) as response, open(sys.argv[2]) as request:
    body, expected = json.load(response), json.load(request)
if not isinstance(body, dict):
    sys.exit("Auth login response must be a JSON object")
if "success" in body or "data" in body or "error" in body:
    if body.get("success") is not True or body.get("error") is not None:
        sys.exit("Auth login response did not report success")
    body = body.get("data")
    if not isinstance(body, dict):
        sys.exit("Auth login response missing data object")
token = body.get("accessToken")
if not isinstance(token, str) or not token or any(c.isspace() for c in token):
    sys.exit("Auth login response missing or invalid access token")
if body.get("employeeNumber") != expected["employeeNumber"]:
    sys.exit("Auth login response account mismatch")
if sys.argv[3] and body.get("role") != sys.argv[3]:
    sys.exit("Auth login returned the wrong role for the procurement check")
print("Authorization: Bearer " + token)
PYTHON
}

check_domain() {
    name=$1
    method=get
    route=
    query='?size=1'
    case "$name" in
        procurement) route=/api/v1/vendors ;;
        item) route=/api/v1/items ;;
        notification) route=/api/v1/notifications ;;
        auth) route=/api/auth/login; method=post ;;
        inventory) route=/api/inventory/warehouses; query= ;;
        sales) route=/api/v1/sales-orders; query='?size=10' ;;
        *) echo "Unknown domain: $name" >&2; return 1 ;;
    esac
    if [ -n "$candidate" ]; then
        docker exec "$router" curl -fsS --max-time 10 "$candidate/v3/api-docs" > "$tmp" || return 1
    else
        curl -fsS --max-time 10 "$base/docs/$name" > "$tmp" || return 1
    fi
    result=$(python3 - "$tmp" "$name" "$route" "$method" <<'PY'
import json
import sys

filename, domain, route, method = sys.argv[1:]
with open(filename) as source:
    spec = json.load(source)
paths = spec.get("paths")
if not spec.get("openapi") or not isinstance(paths, dict):
    sys.exit(f"{domain}: invalid OpenAPI document")
if not paths:
    print("empty")
elif not route or method not in paths.get(route, {}):
    sys.exit(f"{domain}: configure a documented smoke request before deployment")
else:
    print("ready")
PY
) || return 1
    if [ "$result" = empty ]; then
        if [ "$domain" = sales ] && [ "${ERP_EXPECT_EMPTY_SALES:-false}" = true ]; then
            echo "$name: empty OpenAPI document; business API unverified"
            return 0
        fi
        echo "$name: no deployed API to verify" >&2
        return 1
    fi
    if [ "$name" = auth ]; then
        login || return 1
        echo "auth: login returned 200 and issued an access token"
        return 0
    fi
    # Optional root-owned file containing a test account's Authorization header.
    header="/opt/erp/smoke-headers/$name"
    set --
    if [ "$name" = procurement ]; then
        login /opt/erp/smoke-headers/procurement-login.json HQ_STAFF || return 1
        set -- --header "@$auth_header"
    elif [ "$name" = inventory ]; then
        login || return 1
        set -- --header "@$auth_header"
    elif [ -f "$header" ]; then
        set -- --header "@$header"
    elif [ "$name" = item ] || [ "$name" = notification ] || [ "$name" = sales ]; then
        login || return 1
        set -- --header "@$auth_header"
    fi
    if [ -n "$candidate" ]; then
        # Pass credentials on stdin so neither the token nor the host file is exposed in container arguments.
        if [ -f "$header" ] && [ "$name" != procurement ] && [ "$name" != inventory ]; then
            auth_file=$header
        else
            auth_file=$auth_header
        fi
        docker exec -i "$router" curl -fsS --max-time 10 -w '\n%{http_code}' --header @- \
            "$candidate$route$query" < "$auth_file" > "$tmp" || return 1
        require_200 || return 1
        code=200
    else
        code=$(curl -sS --max-time 10 "$@" -o "$tmp" -w '%{http_code}' "$base$route$query") || return 1
    fi
    [ "$code" = 200 ] || { echo "$name: GET $route returned $code" >&2; return 1; }
    validate_page "$name" || return 1
    echo "$name: GET $route 200, list response verified"
}

# Direct probe from the candidate's trusted router, or from a real caller namespace.
if [ "${2:-}" = item-peer ]; then
    login
    case "$3" in item-blue|item-green|erp-item) ;; *) exit 2 ;; esac
    case "$4" in
        router) docker exec -i "$5" curl -fsS --max-time 10 -w '\n%{http_code}' --header @- "http://$3:8082/api/v1/items?size=1" < "$auth_header" > "$tmp" ;;
        caller) docker run --rm -i --network "container:$5" --entrypoint curl "$6" -fsS --max-time 10 -w '\n%{http_code}' --header @- "http://$3:8082/api/v1/items?size=1" < "$auth_header" > "$tmp" ;;
        *) exit 2 ;;
    esac
    require_200
    validate_page item
    exit
fi
if [ "$domain" = api-gateway ]; then
    curl -fsS --max-time 10 "$base/swagger-ui/index.html" > "$tmp"
    grep -q 'swagger-ui-bundle' "$tmp"
    for name in procurement auth item inventory sales notification; do check_domain "$name"; done
else
    check_domain "$domain"
fi
