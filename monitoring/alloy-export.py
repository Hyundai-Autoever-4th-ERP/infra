#!/usr/bin/env python3
"""Export bounded ERP diagnostic facts. Never copy a log message or arbitrary label."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import subprocess
import time

FEED = Path("/var/lib/erp-logs/feed")
MAX_LINES = 2000
MAX_EVENTS = 1200
CHUNK_BYTES = 2 * 1024 * 1024
CONTAINER = re.compile(
    r"erp-dev-(gateway|auth|item|inventory|procurement|sales|notification)-(blue|green)-[0-9]+"
)
STAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{9}Z")
TRACE = re.compile(
    r"\bRequestTraceFilter\s*:\s*requestId=(?P<requestId>[0-9a-f]{32}) "
    r"method=(?P<method>GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) "
    r"route=(?P<route>auth-public|unmatched|(?:auth|item|inventory|procurement|sales|notification)(?:-docs|-health)?) "
    r"status=(?P<status>[1-5][0-9]{2}) durationMs=(?P<durationMs>[0-9]{1,12})"
    r"(?: authUs=[0-9]{1,15} upstreamUs=(?:-1|[0-9]{1,15}))?$"
)
LEVEL = re.compile(r"^\S+\s+(WARN|ERROR|FATAL)\s+[0-9]+\s+---\s+")
CAUSE = re.compile(
    r"^(?:Caused by: )?(?:[A-Za-z0-9_]+\.)+"
    r"(PSQLException|SQLException|RedisConnectionFailureException|ConnectException|"
    r"TimeoutException|SocketTimeoutException|IllegalArgumentException|NullPointerException|"
    r"IllegalStateException|DataIntegrityViolationException|OutOfMemoryError|IOException)\b"
)


def event(line, service, slot):
    stamp, _, message = line.partition(" ")
    if not STAMP.fullmatch(stamp):
        return None
    base = dict(timestamp=stamp, service=service, slot=slot)
    trace = service == "gateway" and TRACE.search(message)
    if trace:
        data = trace.groupdict()
        data["status"] = int(data["status"])
        data["durationMs"] = int(data["durationMs"])
        return dict(base, kind="request", level="INFO", **data)
    level = LEVEL.match(message)
    if level:
        return dict(base, kind="message", level=level[1])
    cause = CAUSE.match(message)
    if cause:
        return dict(base, kind="exception", level="ERROR", errorType=cause[1])
    return None


def prioritize(rows):
    # Cap disk growth during load tests. Prefer errors and recent calls.
    if len(rows) > MAX_EVENTS:
        rows.sort(key=lambda row: (row.get("status", 500) >= 400, row["timestamp"]))
        rows = rows[-MAX_EVENTS:]
    rows.sort(key=lambda row: row["timestamp"])
    return rows


def collect(start, end):
    result = subprocess.run(
        ["/usr/bin/docker", "ps", "-a", "--filter", "name=erp-dev-", "--format", "{{.Names}}"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, text=True,
    )
    counts = dict(containers=0, errors=0, saturated=0)
    rows = []
    for name in result.stdout.splitlines():
        match = CONTAINER.fullmatch(name)
        if not match:
            continue
        counts["containers"] += 1
        command = ["/usr/bin/docker", "logs", "--timestamps", "--tail", str(MAX_LINES),
                   "--since", str(start), "--until", str(end), name]
        # Never store Docker stdout/stderr in the journal, even on failure.
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              encoding="utf-8", errors="replace") as process:
            lines = 0
            for line in process.stdout:
                lines += 1
                row = event(line, *match.groups())
                if row:
                    rows.append(row)
            counts["errors"] += int(process.wait() != 0)
            counts["saturated"] += int(lines >= MAX_LINES)
    counts["omitted"] = max(0, len(rows) - MAX_EVENTS)
    rows = prioritize(rows)
    incomplete = not counts["containers"] or counts["errors"] or counts["saturated"] or counts["omitted"]
    rows.append(dict(timestamp=datetime.fromtimestamp(end, timezone.utc).isoformat(),
                     service="collector", slot="system", kind="scan", events=len(rows),
                     level="WARN" if incomplete else "INFO",
                     **counts))
    return rows


def export(directory, end):
    files = sorted(directory.glob("events-*.ndjson"))
    for path in files[:]:
        if path.stat().st_mtime < end - 3600:
            path.unlink()
            files.remove(path)
    if shutil.disk_usage(directory).free < 2 * 1024**3:
        raise SystemExit("ERP log export paused below 2 GiB free")
    cursor = directory / ".cursor"
    start = max(end - 300, int(cursor.read_text()) if cursor.exists() else end - 60)
    if start >= end:
        return
    rows = collect(start, end)
    if not files or files[-1].stat().st_size >= CHUNK_BYTES:
        files.append(directory / f"events-{end}.ndjson")
    with files[-1].open("a", encoding="ascii") as output:
        for row in rows:
            output.write(json.dumps(row, separators=(",", ":")) + "\n")
    for path in files[:-4]:
        path.unlink()
    tmp = directory / ".next"
    tmp.write_text(str(end))
    tmp.replace(cursor)


if __name__ == "__main__":
    export(FEED, int(time.time()) - 2)
