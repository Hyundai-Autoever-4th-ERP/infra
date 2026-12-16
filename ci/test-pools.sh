#!/bin/sh
set -eu
for domain in AUTH ITEM PROCUREMENT SALES NOTIFICATION INVENTORY; do
    export "${domain}_IMAGE=fixture" "${domain}_DB_URL=unused" "${domain}_DB_PASSWORD=unused"
done
export JWT_SECRET=unused AUTH_REDIS_PASSWORD=auth GATEWAY_REDIS_PASSWORD=gateway GATEWAY_IMAGE=fixture
docker compose -f compose.dev.yaml -f compose.blue-green.yaml --profile slots --profile legacy config --format json |
docker run -i --rm python:3.13-alpine python -c '
import json,sys
services=json.load(sys.stdin)["services"]
for name in ("auth","inventory","sales","item","notification","procurement"):
    for slot in ("erp-"+name,name+"-blue",name+"-green"):
        env=services[slot]["environment"]
        assert env["SPRING_DATASOURCE_HIKARI_MINIMUM_IDLE"]=="2",slot
        assert env["SPRING_DATASOURCE_HIKARI_MAXIMUM_POOL_SIZE"]=="6",slot
        assert env["SPRING_DATASOURCE_HIKARI_IDLE_TIMEOUT"]=="120000",slot
for slot in ("gateway-blue","gateway-green","redis"):
    assert not any("HIKARI" in k for k in services[slot].get("environment",{}))
print("18 DB pools validated")
'
