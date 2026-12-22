#!/usr/bin/env python3
"""Bounded, read-only ERP API comparison. Run on the development host only."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPSConnection
from pathlib import Path
from math import ceil
import fcntl
import json
import time

HOST = 'cog-erp.duckdns.org'
ROUTES = {
    "auth": "users/me", "item": "v1/items?size=1", "notification": "v1/notifications?size=1",
    "inventory": "inventory/warehouses", "procurement": "v1/vendors?size=1", "sales": "v1/sales-orders?size=10"
}


def request(client, path, token):
    start = time.monotonic()
    client.request("GET", "/api/" + path, headers={"Authorization": "Bearer " + token})
    response = client.getresponse()
    if response.status != 200 or not json.load(response)["success"]:
        raise RuntimeError(f"Failed {path} (HTTP {response.status})")
    return (time.monotonic() - start) * 1000


def report(name, samples):
    ordered = sorted(samples)
    print(name, len(samples), "p50/p95/p99 ms", *(round(ordered[ceil(p * len(samples)) - 1], 2)
                                               for p in (.5, .95, .99)))


def main():
    lock = open("/opt/erp/.deploy.lock", "rb")
    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    if Path("/opt/erp/blue-green/transition.json").exists():
        raise RuntimeError("Deployment pending")
    auth = HTTPSConnection(HOST, timeout=5)
    auth.request("POST", "/api/auth/login", Path("/opt/erp/smoke-headers/auth-profile-login.json").read_bytes(),
                 {"Content-Type": "application/json"})
    token = json.load(auth.getresponse())["data"]["accessToken"]
    auth.close()
    clients = {key: HTTPSConnection(HOST, timeout=4) for key in ROUTES}
    delays = {key: [] for key in ROUTES}
    with ThreadPoolExecutor(len(ROUTES)) as pool:
        for batch in range(120):
            if batch in (0, 30):
                start = time.monotonic()
            pending = {k: pool.submit(request, clients[k], path, token) for k, path in ROUTES.items()}
            for key, result in pending.items():
                latency = result.result()
                if batch >= 30:
                    delays[key].append(latency)
            time.sleep(max(0, start + ((batch if batch < 30 else batch - 30) + 1) / 3 - time.monotonic()))
    elapsed = time.monotonic() - start
    samples = [v for group in delays.values() for v in group]
    print("success/s", round(len(samples) / elapsed, 2))
    report("total", samples)
    for key in ROUTES:
        clients[key].close()
        report(key, delays[key])


if __name__ == "__main__":
    main()
