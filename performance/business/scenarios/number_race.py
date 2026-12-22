"""Optional post-run reproduction of number allocation conflicts. Creates unprocessed test orders."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from races import DATE, HQ, login, request


def pair(purchase, attempt):
    users = [11, 12] if purchase else [51, 52]
    path = "purchase-orders" if purchase else "sales-orders"
    gate = threading.Barrier(2)
    data = (
        dict(vendorCode="VD-001", targetWarehouseCode=HQ, expectedArrival=DATE)
        if purchase
        else dict(requestedDeliveryDate=DATE)
    )
    data.update(lines=[dict(sku="LT-200", quantity=1)], note=f"number-race-{attempt}")
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda i: request(i, path, data, gate), users))
    overlap = min(r["end"] for r in results) - max(r["start"] for r in results)
    return {
        "attempt": attempt,
        "path": path,
        "responses": results,
        "overlap_ns": overlap,
    }


if __name__ == "__main__":
    for actor in [11, 12, 51, 52]:
        login(actor)
    seen = set()
    with Path("number-race.jsonl").open("x") as out:
        for po in [False, True]:
            for attempt in range(1, 6):
                result = pair(po, attempt)
                print(json.dumps(result), file=out, flush=True)
                if result["overlap_ns"] <= 0:
                    raise RuntimeError("requests did not overlap")
                for response in result["responses"]:
                    number = response["number"]
                    if response["http"] != 201 or not number or number in seen:
                        raise RuntimeError("order number allocation failed")
                    seen.add(number)
