#!/bin/sh
set -eu
base=https://3.35.239.80
domain=${1#erp-}
check_doc() {
    curl -fsS --max-time 10 "$base/docs/$1" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["openapi"] and isinstance(d["paths"],dict); print(sys.argv[1], "OpenAPI 200,", len(d["paths"]), "paths")' "$1"
}
case "$domain" in
    api-gateway)
        curl -fsS --max-time 10 "$base/swagger-ui/index.html" | grep -q 'swagger-ui-bundle'
        for name in procurement auth item inventory sales notification; do check_doc "$name"; done
        ;;
    *) check_doc "$domain" ;;
esac
case "$domain" in
    procurement|api-gateway)
        curl -fsS --max-time 10 "$base/api/v1/vendors?size=1" | python3 -c 'import json,sys; assert isinstance(json.load(sys.stdin)["content"], list); print("GET /api/v1/vendors 200")' ;;
    *) echo "Business API smoke test pending for $domain" ;;
esac
