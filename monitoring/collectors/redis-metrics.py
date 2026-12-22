#!/usr/bin/env python3
"""Collect a fixed set of numeric Redis INFO fields through the local Docker socket."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

TARGET = Path("/var/lib/erp-metrics/redis.prom")
FIELDS = {
    "used_memory": ("memory_used_bytes", "Memory allocated by Redis in bytes."),
    "maxmemory": ("maxmemory_bytes", "Redis memory limit in bytes, zero if unlimited."),
    "connected_clients": ("connected_clients", "Client connections including the observer."),
    "maxclients": ("maxclients", "Configured maximum number of connected clients."),
    "blocked_clients": ("blocked_clients", "Clients waiting on a blocking Redis operation."),
    "rejected_connections": ("rejected_connections_total", "Connections refused at the client limit."),
    "evicted_keys": ("evicted_keys_total", "Keys evicted under memory pressure."),
    "total_commands_processed": ("commands_processed_total", "Commands processed by Redis."),
    "errorstat_OOM": ("oom_errors_total", "Out-of-memory errors returned by Redis."),
}


def read_info():
    # redis-cli inherits REDISCLI_AUTH inside the existing container. Never inspect its environment.
    return subprocess.run(
        ["/usr/bin/docker", "exec", "erp-dev-redis-1", "redis-cli", "--raw",
         "INFO", "memory", "stats", "clients", "errorstats"],
        check=True, timeout=8, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={"PATH": "/usr/bin:/bin"},
    ).stdout.decode("ascii")


def sample(name, value, description):
    kind = "counter" if name.endswith("_total") else "gauge"
    key = "erp_redis_" + name
    return f"# HELP {key} {description}\n# TYPE {key} {kind}\n{key} {value}\n"


def measurements(raw):
    fields = {}
    lines = raw.splitlines()
    if "# Errorstats" not in lines:
        raise ValueError("Missing Redis error statistics")
    for line in lines:
        key, _, value = line.partition(":")
        if key not in FIELDS:
            continue
        if key == "errorstat_OOM":
            if not value.startswith("count="):
                raise ValueError("Invalid Redis error count")
            value = value[6:]
        if key in fields or not re.fullmatch("[0-9]{1,20}", value):
            raise ValueError("Invalid Redis counter")
        fields[key] = int(value)
    # The noeviction policy can reject writes without evicting a single key.
    # Redis omits an individual error type until the first occurrence.
    fields.setdefault("errorstat_OOM", 0)
    if fields.keys() != FIELDS.keys():
        raise ValueError("Incomplete Redis INFO response")
    output = [sample(name, fields[key], desc) for key, (name, desc) in FIELDS.items()]
    if fields["maxmemory"]:
        percent = 100 * fields["used_memory"] / fields["maxmemory"]
        output.append(sample("memory_used_percent", round(percent, 4), "Redis allocated memory as a percentage of maxmemory."))
    return "".join(output)


def main():
    try:
        content = measurements(read_info())
        success = 1
    except (OSError, subprocess.SubprocessError, ValueError):
        # Replace the old samples on failure. The collector must not log Redis or Docker responses.
        content = ""
        success = 0
    content += sample("scrape_success", success, "Whether the latest Redis INFO request was complete.")
    content += sample("scrape_timestamp_seconds", int(time.time()), "Unix time of the latest Redis INFO attempt.")
    with tempfile.NamedTemporaryFile("w", dir=TARGET.parent, delete=False) as stream:
        stream.write(content)
        os.fchmod(stream.fileno(), 0o644)
    os.replace(stream.name, TARGET)


if __name__ == "__main__":
    main()
