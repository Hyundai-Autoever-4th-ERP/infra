#!/usr/bin/env python3
"""Publish numeric summaries of completed Jenkins builds without copying logs or job parameters."""
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
import xml.etree.ElementTree as ET

JOBS = ("erp-dev-release", "erp-auth", "erp-inventory", "erp-item",
        "erp-notification", "erp-procurement", "erp-sales", "infra")
RESULTS = {"SUCCESS", "FAILURE", "UNSTABLE", "NOT_BUILT", "ABORTED"}
MAX_XML = 2 * 1024 * 1024


def jenkins_home():
    template = '{{range .Mounts}}{{if eq .Destination "/var/jenkins_home"}}{{println .Source}}{{end}}{{end}}'
    source = subprocess.check_output(["docker", "inspect", "--type", "container", "--format", template,
                                      "jenkins"], text=True, timeout=8).strip()
    if not source.startswith("/") or source == "/" or "\n" in source:
        raise ValueError("Missing Jenkins home mount")
    return source


@contextmanager
def directory(*parts, parent=None):
    # Jenkins writes these paths. Never follow a job, branch or build symlink as root.
    with ExitStack() as stack:
        for part in parts:
            parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        yield parent


def read_build(folder, number):
    descriptor = os.open("build.xml", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_XML:
            return None
        data = stream.read(MAX_XML + 1)
    if len(data) > MAX_XML or b"<!DOCTYPE" in data or b"<!ENTITY" in data or b"\x00" in data:
        return None
    root = ET.fromstring(data.decode("utf-8"))
    result = root.findtext("result")
    if result not in RESULTS or root.findtext("completed", "true") != "true":
        return None
    stamp = root.findtext("startTime")
    if not stamp or stamp == "0":
        stamp = root.findtext("timestamp", "")
    duration = root.findtext("duration", "")
    if not re.fullmatch("[1-9][0-9]{12}", stamp) or not re.fullmatch("[0-9]{1,12}", duration):
        return None
    return dict(number=int(number), success=int(result == "SUCCESS"),
                duration_s=int(duration) / 1000, ts=int(stamp) // 1000)


def latest_build(*path):
    try:
        with directory(*path, "builds") as builds:
            numbers = [name for name in os.listdir(builds) if re.fullmatch("[1-9][0-9]{0,9}", name)]
            for number in sorted(numbers, key=int, reverse=True)[:16]:
                try:
                    with directory(number, parent=builds) as folder:
                        build = read_build(folder, number)
                    if build:
                        return build
                except (OSError, ET.ParseError, ValueError):
                    # An interrupted or rotating build must not expose raw XML through exception logs.
                    continue
    except (FileNotFoundError, NotADirectoryError):
        pass
    return None


def collect(home):
    jobs = {}
    for name in JOBS:
        latest = [latest_build(home, "jobs", name, *suffix) for suffix in ((), ("branches", "main"))]
        completed = [build for build in latest if build]
        if completed:
            jobs[name] = max(completed, key=lambda build: build["ts"])
    root = os.statvfs("/")
    used = root.f_blocks - root.f_bfree
    disk = round(100 * used / (used + root.f_bavail), 2)
    mem = next(int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
               if line.startswith("MemAvailable:"))
    return dict(at=int(time.time()), disk_used_pct=disk, mem_avail_mib=mem // 1024, jobs=jobs)


def publish(metrics):
    value = json.dumps(metrics, separators=(",", ":"), allow_nan=False)
    if len(value.encode()) >= 4096:
        raise ValueError("Jenkins summary exceeds parameter limit")
    subprocess.run(["aws", "ssm", "put-parameter", "--name", "/erp/monitoring/jenkins",
                    "--type", "String", "--value", value, "--overwrite", "--region", "ap-northeast-2"],
                   check=True, stdout=subprocess.DEVNULL, timeout=25)


if __name__ == "__main__":
    publish(collect(jenkins_home()))
