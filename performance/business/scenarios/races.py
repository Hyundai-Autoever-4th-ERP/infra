"""Run from a fresh sandbox. A failed invariant stops the run before the next pair."""

import concurrent.futures
import datetime
import json
import subprocess
import threading
import time
from pathlib import Path

import requests

BASE = "https://localhost:18443/api/"
HQ = "WH-HQ-001"
DATE = str(datetime.date.today() + datetime.timedelta(days=3))
sessions = {}


def sql(query):
    cmd = [
        "docker",
        "compose",
        "-f",
        "compose.json",
        "exec",
        "-T",
        "db",
        "psql",
        "-XAt",
        "-U",
        "postgres",
        "inventory_db",
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        query,
    ]
    return subprocess.check_output(cmd, text=True).strip().splitlines()


def login(i):
    s = requests.Session()
    s.verify = "cert/server.pem"
    r = s.post(
        BASE + "auth/login",
        json=dict(employeeNumber=f"LT{i:04}", password=Path("password").read_text()),
        timeout=15,
    )
    r.raise_for_status()
    s.headers["Authorization"] = "Bearer " + r.json()["data"]["accessToken"]
    sessions[i] = s


def request(i, path, body=None, gate=None):
    s = sessions[i]
    if gate:
        gate.wait(10)
    start = time.time_ns()
    r = s.request(
        "GET" if body is None else "POST",
        BASE + path,
        json=body,
        timeout=20,
        allow_redirects=False,
    )
    end = time.time_ns()
    payload = r.json()
    if gate:
        return dict(
            actor=i,
            path=path,
            start=start,
            end=end,
            http=r.status_code,
            number=(payload.get("data") or {}).get("soNumber") or (payload.get("data") or {}).get("poNumber")
            if path in ("purchase-orders", "sales-orders") else None,
            error=(payload.get("error") or {}).get("code"),
            rid=r.headers.get("X-Request-Id"),
        )
    if not r.ok or not payload.get("success"):
        raise RuntimeError(path, r.status_code, payload.get("error"))
    return payload["data"]


def create(sku, n, i=51):
    po = i <= 50
    prefix = "purchase-orders/" if po else "sales-orders/"
    data = (
        dict(vendorCode="VD-001", targetWarehouseCode=HQ, expectedArrival=DATE)
        if po
        else dict(requestedDeliveryDate=DATE)
    )
    obj = request(i, prefix[:-1], dict(data, lines=[dict(sku=sku, quantity=n)]))
    return prefix + obj["poNumber" if po else "soNumber"]


def action(i, path, verb):
    current = request(i, path)
    body = {} if verb == "approve" else dict(version=current["version"])
    if verb == "ship":
        body["shippedDate"] = str(
            datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).date()
        )
    if verb == "cancel":
        body["reason"] = "부하 검증"
    if verb == "receive" and path.startswith("sales"):
        body["items"] = [
            dict(sku=x["sku"], receivedQuantity=x["quantity"]) for x in current["lines"]
        ]
    return i, path + "/" + verb, body


def state(sku):
    stock = sql(
        f"SELECT warehouse_code,current_stock,reserved_stock FROM stocks WHERE sku='{sku}' ORDER BY 1"
    )
    moves = sql(
        f"SELECT reference_no,warehouse_code,quantity_change FROM stock_movements WHERE sku='{sku}' ORDER BY 1,2"
    )
    reserved = sql(
        f"SELECT reference_no,quantity FROM reservations JOIN reservation_items ON reservations.id=reservation_id WHERE sku='{sku}' AND status='RESERVED' ORDER BY 1"
    )
    return dict(stock=stock, moves=moves, reserved=reserved)


def trial(case, sku):
    paths = []

    def order(n, actor=51, stage="new"):
        path = create(sku, n, actor)
        paths.append(path)
        if actor <= 50:
            request(*action(1, path, "confirm"))
        if stage in ("approved", "shipped"):
            request(*action(1, path, "approve"))
        if stage == "shipped":
            request(*action(11, path, "ship"))
        return path

    if case == "compete":
        pair = [action(1, order(7), "approve"), action(2, order(7, 52), "approve")]
    elif case == "ship_two":
        pair = [
            action(11, order(3, 51, "approved"), "ship"),
            action(12, order(4, 52, "approved"), "ship"),
        ]
    elif case in ("in_same", "in_two"):
        po = order(3, 11)
        pair = [
            action(11, po, "receive"),
            action(12, po if case == "in_same" else order(4, 12), "receive"),
        ]
    elif case == "in_out":
        pair = [
            action(11, order(3, 11), "receive"),
            action(12, order(4, 51, "approved"), "ship"),
        ]
    else:
        path = order(3, 51, dict(ship="approved", receive="shipped").get(case, "new"))
        actors = {
            "approve": (1, 2),
            "ship": (11, 12),
            "receive": (51, 53),
            "cancel": (1, 51),
        }[case]
        pair = [
            action(actors[0], path, "approve" if case == "cancel" else case),
            action(actors[1], path, case),
        ]
    before = state(sku)
    gate = threading.Barrier(2)
    with concurrent.futures.ThreadPoolExecutor(2) as ex:
        responses = list(ex.map(lambda x: request(*x, gate), pair))
    overlap = min(r["end"] for r in responses) - max(r["start"] for r in responses)
    statuses = [
        request(11 if p.startswith("purchase") else 1, p)["status"] for p in paths
    ]
    after = state(sku)
    result = dict(
        case=case,
        sku=sku,
        before=before,
        requests=responses,
        overlap_ns=overlap,
        statuses=statuses,
        after=after,
    )
    with open("races.jsonl", "a") as out:
        print(json.dumps(result), file=out)
    print(case, sku, statuses, [r["http"] for r in responses], after, flush=True)
    expected = {
        "compete": ["APPROVED", "REQUESTED"],
        "ship_two": ["SHIPPED"] * 2,
        "in_same": ["RECEIVED"],
        "in_two": ["RECEIVED"] * 2,
        "approve": ["APPROVED"],
        "ship": ["SHIPPED"],
        "receive": ["RECEIVED"],
        "in_out": ["RECEIVED", "SHIPPED"],
    }
    if case == "cancel":
        assert statuses in (["APPROVED"], ["CANCELLED"]), result
    else:
        assert sorted(statuses) == sorted(expected[case]), result
    assert all(200 <= r["http"] < 300 or r["http"] == 409 for r in responses), result
    assert any(200 <= r["http"] < 300 for r in responses), result
    if case == "compete":
        assert any(
            r["http"] == 409 and r["error"] == "SALES_ORDER_INSUFFICIENT_STOCK"
            for r in responses
        ), result
    current, reserved, movements, holds = 10, 0, [], []
    for j, (path, status) in enumerate(zip(paths, statuses)):
        no = path.split("/")[1]
        n = 7 if case == "compete" else 3 + j
        if status == "APPROVED":
            reserved += n
            holds.append(f"{no}|{n}")
        if status in ("SHIPPED", "RECEIVED"):
            qty = n if no.startswith("PO") else -n
            current += qty
            movements.append(f"{no}|{HQ}|{qty}")
    stocks = [f"{HQ}|{current}|{reserved}"]
    if case == "receive":
        stocks.append("WH-BR-001|3|0")
        movements.append(f"{no}|WH-BR-001|3")
    assert after == dict(
        stock=sorted(stocks), reserved=sorted(holds), moves=sorted(movements)
    ), result
    return overlap > 0


if __name__ == "__main__":
    for i in (1, 2, 11, 12, 51, 52, 53):
        login(i)
    existing = sql(
        "SELECT sku FROM stocks WHERE warehouse_code='WH-HQ-001' AND current_stock=10 AND reserved_stock=0 AND sku LIKE 'LT-%'"
    )
    used = (
        {json.loads(x)["sku"] for x in Path("races.jsonl").read_text().splitlines()}
        if Path("races.jsonl").exists()
        else set()
    )
    pool = iter(
        [
            f"LT-{i}"
            for i in range(1, 99)
            if f"LT-{i}" in existing and f"LT-{i}" not in used
        ]
    )
    for case in (
        "compete",
        "ship_two",
        "in_same",
        "in_two",
        "approve",
        "ship",
        "receive",
        "cancel",
        "in_out",
    ):
        for repeat in range(3):
            while not trial(case, next(pool)):
                pass
