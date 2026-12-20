"""Read one isolated run. Join the first displayed item list to its server logs."""
import gzip
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path


def stats(values):
    ordered = sorted(values)
    return dict(n=len(ordered), **{
        name: round(ordered[math.ceil(len(ordered) * p) - 1], 3)
        for name, p in (("p50", .50), ("p95", .95), ("p99", .99), ("max", 1))
        if ordered
    })


def first_request(root, first):
    result = {"screenMs": round(first["ms"], 2)}
    for name in ["requestOffsetMs", "responseEndMs", "domMs", "assetBytes"]:
        result[name] = first.get(name)
    for service in ("gateway", "erp-item"):
        with gzip.open(root / (service + ".gz"), "rt", errors="replace") as logs:
            row = next(line for line in logs if "requestId=" + first["rid"] + " " in line)
        fields = dict(re.findall(r"(\w+)=(\d+)", row))
        result[service + "Ms"] = int(fields["durationMs"])
        for key in ("beforeLookupUs", "repositoryUs", "afterLookupUs", "authUs"):
            if key in fields:
                result[key] = int(fields[key])
    return result


def analyze(root):
    start = json.loads((root / "result.json").read_text())["start"]
    events = list(map(json.loads, next(root.glob("run-*/events.jsonl")).open()))
    items = [r for r in events if r["kind"] == "screen" and r["path"] == "items"]
    report = first_request(root, items[0])
    report["over2s"] = sum(r["ms"] >= 2000 for r in items)
    report["subsequent"] = stats(r["ms"] for r in items[1:])
    waits = list(map(json.loads, (root / "waits.jsonl").open()))
    for first, label in [(True, "firstSecond"), (False, "otherSeconds")]:
        def selected(t):
            return 540 <= t - start < 1140 and (t % 60 < 1) == first

        samples = [row for row in waits if selected(row["at"])]
        api = [e["ms"] for e in events if e["kind"] == "api" and selected(e["at"])]
        observed = Counter()
        for row in samples:
            # Count samples, not sessions. Short waits can be missed.
            observed.update({kind for backend, kind, _, count in row["counts"]
                             if backend == "client backend" and count})
        report[label] = dict(api=stats(api), over100=sum(x > 100 for x in api),
                             poll=stats(s["ms"] for s in samples), samplesWith=dict(observed))
    return report


if __name__ == "__main__":
    print(json.dumps(analyze(Path(sys.argv[1])), indent=2))
