"""Compare orders to exact movements and reservations, independently of HTTP status."""

import json
import sys
from collections import Counter
from math import ceil
from pathlib import Path


def distribution(values, limit=None):
    ordered = sorted(values)
    if not ordered:
        return {"n": 0}
    result = {"n": len(ordered)}
    for key, q in [("p95", 0.95), ("p99", 0.99), ("max", 1)]:
        result[key] = round(ordered[ceil(q * len(ordered)) - 1], 2)
    if limit:
        result.update(over=sum(x >= limit for x in ordered))
    return result


def reconcile(before, after):
    initial = {
        tuple(row.split("|")[:2]): list(map(int, row.split("|")[2:]))
        for row in before["stock"]
    }
    actual = {
        tuple(row.split("|")[:2]): list(map(int, row.split("|")[2:]))
        for row in after["stock"]
    }
    expected, holds = Counter(), Counter()
    states = Counter()
    orders = set()
    for kind in ("po", "so"):
        for row in set(after[kind]) - set(before[kind]):
            number, destination, status, sku, quantity = row.split("|")
            n = int(quantity)
            states[kind + "_" + status] += 1
            orders.add(number)
            if kind == "so":
                if status in ("SHIPPED", "RECEIVED"):
                    expected[(number, sku, "WH-HQ-001", -n)] += 1
                elif status == "APPROVED":
                    holds[(number, sku, n)] += 1
                    initial[("WH-HQ-001", sku)][1] += n
            if status == "RECEIVED":
                expected[number, sku, destination, n] += 1
    for (_, sku, wh, n), count in expected.items():
        initial.setdefault((wh, sku), [0, 0])[0] += n * count
    movements = Counter()
    for raw, count in (Counter(after["moves"]) - Counter(before["moves"])).items():
        no, sku, wh, n = raw.split("|")
        movements[no, sku, wh, int(n)] += count
    reservations = Counter()
    for raw, count in (
        Counter(after["reserved"]) - Counter(before["reserved"])
    ).items():
        no, sku, n = raw.split("|")
        reservations[no, sku, int(n)] += count
    return dict(
        states=states,
        orders=len(orders),
        movements=sum(movements.values()),
        extra=list((movements - expected).elements()),
        missing=list((expected - movements).elements()),
        missing_holds=list((holds - reservations).elements()),
        extra_holds=list((reservations - holds).elements()),
        stock_delta=[
            k for k in set(actual) | set(initial) if actual.get(k) != initial.get(k)
        ],
        invalid_stock=sum(q < r or r < 0 for q, r in actual.values()),
        outbox=after["outbox"],
    )


def summarize(folder):
    events = [json.loads(x) for x in (folder / "events.jsonl").read_text().splitlines()]
    start = next(x["at"] for x in events if x["kind"] == "begin")
    samples = [
        e for e in events if e["kind"] == "sample" and 540 <= e["at"] - start < 1140
    ]
    held = [e for e in events if 540 <= e["at"] - start < 1140]
    report = {
        "start": start,
        "end": events[-1]["at"],
        "samples": len(samples),
        "shortfall": [e for e in samples if e["valid"] != 250 or e["hq"] != 50],
        "max_gap": max(
            [round(b["at"] - a["at"], 3) for a, b in zip(samples, samples[1:])] or [0]
        ),
        "sse_counts": Counter(e["sse"] for e in samples),
    }
    for label, rows in [("all", events), ("hold", held)]:
        api = [x for x in rows if x["kind"] == "api" and "status" in x]
        data = {
            "requests": len(api),
            "api_ms": distribution(e["ms"] for e in api),
            "codes": Counter(e["status"] for e in api),
            "errors": Counter(e["error"] for e in api if e.get("error")),
            "client_errors": Counter(
                x["error"] for x in rows if x["kind"] == "api" and "status" not in x
            ),
            "sessions": len(set(x["id"] for x in rows if x["kind"] == "session")),
            "refresh_ok": sum(
                x["path"] == "auth/refresh" and x["status"] == 200 for x in api
            ),
            "events": Counter(x["kind"] for x in rows),
            "done": Counter(x["no"][:2] for x in rows if x.get("step") == "done"),
        }
        for page, limit in [("items", 2000), ("sales-orders", 5000)]:
            data[page] = distribution(
                (x["ms"] for x in rows if x["kind"] == "screen" and x["path"] == page),
                limit,
            )
        data["same_order_count"] = len(
            {x.get("order") for x in rows if x["kind"] == "screen"}
            & {x["no"] for x in rows if x["kind"] == "handoff"}
        )
        data["slowest"] = sorted(api, key=lambda x: x["ms"], reverse=True)[:5]
        report[label] = data
    if Path("before.json").exists() and Path("settled.json").exists():
        baseline = json.loads(Path("before.json").read_text())
        if baseline["time"] >= start:
            raise ValueError("DB baseline was collected after the run started")
        report["db"] = reconcile(
            *[json.loads(Path(f).read_text()) for f in ["before.json", "settled.json"]]
        )
    return report


if __name__ == "__main__":
    print(json.dumps(summarize(Path(sys.argv[1])), indent=2, ensure_ascii=False))
