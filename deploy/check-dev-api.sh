#!/bin/sh
set -eu
base=${ERP_SMOKE_BASE:-https://cog-erp.duckdns.org}
domain=${1#erp-}
work=$(mktemp -d)
tmp=$work/response
auth_header=$work/authorization
headers=$work/headers
trap 'rm -f "$tmp" "$auth_header" "$headers" "$work/pending"; rmdir "$work"' EXIT
candidate=
router=
if [ "${2:-}" = candidate ]; then
    candidate=http://${3:?Missing candidate address}
    router=${4:?Missing router container}
fi

# Only the public switch probe has an expected slot. Direct probes bypass the router.
check_slot() {
    [ -n "${ERP_SMOKE_EXPECTED_SLOT:-}" ] || return 0
    slot_domain=$1
    if [ "$domain" = api-gateway ]; then
        slot_domain=gateway
    elif [ "$slot_domain" != "$domain" ]; then
        return 0  # Auth login used to probe a different service.
    fi
    awk -v header="x-erp-$slot_domain-slot:" -v slot="$ERP_SMOKE_EXPECTED_SLOT" '
        tolower($1) == header { sub(/\r$/, ""); count++; if (NF == 2 && $2 == slot) valid++ }
        END { exit !(count == 1 && valid == 1 && (slot == "blue" || slot == "green")) }
    ' "$headers" || { echo "$slot_domain: expected a single matching slot header" >&2; return 1; }
}

# Curl in a container writes JSON and status to stdout. Match the exact expected status.
require_status() {
    python3 - "$tmp" "${1:-200}" <<'PYTHON'
from pathlib import Path
import sys
file = Path(sys.argv[1])
body, _, code = file.read_bytes().rpartition(b"\n")
if code != sys.argv[2].encode():
    sys.exit("Internal API did not return HTTP " + sys.argv[2])
file.write_bytes(body)
PYTHON
}

validate_response() {
    python3 - "$tmp" "$1" "${2:-}" <<'PYTHON'
import json
import sys

domain = sys.argv[2]
try:
    with open(sys.argv[1]) as source:
        body = json.load(source)
except ValueError:
    sys.exit(f"{domain}: invalid JSON response")

def text(row, field):
    return isinstance(row.get(field), str) and bool(row[field].strip())

def user(row):
    return isinstance(row, dict) and all(text(row, field) for field in ("employeeNumber", "role", "userStatus"))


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
elif domain == "profile":
    with open(sys.argv[3]) as source:
        expected = json.load(source)["employeeNumber"]
    if not user(data) or data["employeeNumber"] != expected or data["userStatus"] != "ACTIVE":
        sys.exit("auth: expected the active login account at /api/users/me")
elif not isinstance(data, dict) or not isinstance(data.get("content"), list):
    sys.exit(f"{domain}: expected a list at data.content")
elif domain == "auth":
    rows = data["content"]
    if not rows or len(rows) > 20 or not all(user(row) for row in rows):
        sys.exit("auth: invalid first page of users")
elif domain in ("item", "notification"):
    # These probes request page zero with size one. Empty datasets are valid.
    rows = data["content"]
    fields = ("page", "size", "totalElements", "totalPages")
    if any(type(data.get(field)) is not int or data[field] < 0 for field in fields):
        sys.exit(f"{domain}: invalid page metadata")
    if (data["page"] != 0 or data["size"] != 1 or data["totalPages"] != data["totalElements"]
            or len(rows) != min(1, data["totalElements"])):
        sys.exit(f"{domain}: unexpected first page for size=1")
    for row in rows:
        if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0:
            sys.exit(f"{domain}: invalid row id")
        if domain == "item" and not (text(row, "sku") and text(row, "name") and type(row.get("active")) is bool):
            sys.exit("item: expected sku, name and active")
        if domain == "notification" and not all(text(row, field) for field in ("type", "summary", "createdAt")):
            sys.exit("notification: expected type, summary and createdAt")
PYTHON
}

login() {
    credentials=${1:-/opt/erp/smoke-headers/auth-login.json}
    if [ ! -f "$credentials" ] || [ ! -s "$credentials" ]; then
        echo "Auth login check requires $credentials" >&2
        return 1
    fi
    if [ -n "$candidate" ] && [ "$domain" = auth ]; then
        docker exec -i "$router" curl -fsS --max-time 10 -w '\n%{http_code}' -H 'Content-Type: application/json' \
            --data-binary @- "$candidate/api/auth/login" < "$credentials" > "$tmp" || return 1
        require_status || return 1
        code=200
    else
        code=$(curl -sS --max-time 10 -H 'Content-Type: application/json' \
            --data-binary "@$credentials" -D "$headers" -o "$tmp" -w '%{http_code}' "$base/api/auth/login") || return 1
    fi
    [ "$code" = 200 ] || { echo "auth: login returned $code" >&2; return 1; }
    if [ -z "$candidate" ]; then check_slot auth || return 1; fi
    rm -f "$work/pending"
    python3 - "$tmp" "$credentials" "${2:-}" "$work/pending" > "$auth_header" <<'PYTHON' || return 1
import json, sys
try:
    with open(sys.argv[1]) as response, open(sys.argv[2]) as request:
        body, expected = json.load(response), json.load(request)
except ValueError:
    sys.exit("Auth login request or response was not valid JSON")
if not isinstance(expected, dict) or not isinstance(expected.get("employeeNumber"), str) or not expected["employeeNumber"]:
    sys.exit("Auth login requires an employee number")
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
    sys.exit("Auth login returned the wrong role for the requested check")
if body.get("passwordChangeRequired") is True:
    open(sys.argv[4], "w").close()
print("Authorization: Bearer " + token)
PYTHON
}

# Never place credentials or response bodies in command arguments or deployment logs.
get_authenticated() {
    expected_code=${3:-200}
    if [ -n "$candidate" ]; then
        docker exec -i "$router" curl -sS --max-time 10 -w '\n%{http_code}' --header @- \
            "$candidate$1" < "$2" > "$tmp" || return 1
        require_status "$expected_code" || return 1
    else
        code=$(curl -sS --max-time 10 --header "@$2" -D "$headers" -o "$tmp" -w '%{http_code}' "$base$1") || return 1
        [ "$code" = "$expected_code" ] || { echo "$name: GET $1 returned $code" >&2; return 1; }
        check_slot "$name" || return 1
    fi
}

check_auth() {
    profile=/opt/erp/smoke-headers/auth-profile-login.json
    if [ -e "$profile" ] || [ -L "$profile" ]; then
        login "$profile" || return 1
    else
        login || return 1
    fi
    if [ -e "$work/pending" ] && [ "$credentials" != "$profile" ]; then
        # A first-login account can only change its password or log out.
        get_authenticated /api/users/me "$auth_header" 403 || return 1
        python3 - "$tmp" <<'PYTHON' || return 1
import json, sys
with open(sys.argv[1]) as source:
    body = json.load(source)
if (body.get("error") or {}).get("code") != "PASSWORD_CHANGE_REQUIRED":
    sys.exit("auth: unexpected rejection of first-login account")
PYTHON
        echo "auth: password change enforced, SKIPPED active profile check"
    else
        get_authenticated /api/users/me "$auth_header" || return 1
        validate_response profile "$credentials" || return 1
        echo "auth: login and GET /api/users/me verified"
    fi
    admin=/opt/erp/smoke-headers/auth-admin-login.json
    if [ ! -e "$admin" ] && [ ! -L "$admin" ]; then
        echo "auth: SKIPPED GET /api/users (auth-admin-login.json not configured)"
        return 0
    fi
    login "$admin" ADMIN || return 1
    get_authenticated '/api/users?page=0&size=20' "$auth_header" || return 1
    validate_response auth || return 1
    echo "auth: GET /api/users verified with ADMIN"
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
        check_auth
        return
    fi
    # Optional root-owned file containing a test account's Authorization header.
    header="/opt/erp/smoke-headers/$name"
    if [ "$name" = procurement ]; then
        login /opt/erp/smoke-headers/procurement-login.json HQ_STAFF || return 1
        header=$auth_header
    elif [ "$name" = inventory ] || [ ! -f "$header" ]; then
        login || return 1
        header=$auth_header
    fi
    get_authenticated "$route$query" "$header" || return 1
    validate_response "$name" || return 1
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
    require_status
    validate_response item
    exit
fi
if [ "$domain" = api-gateway ]; then
    curl -fsS --max-time 10 "$base/swagger-ui/index.html" > "$tmp"
    grep -q 'swagger-ui-bundle' "$tmp"
    for name in procurement auth item inventory sales notification; do check_domain "$name"; done
else
    check_domain "$domain"
fi
