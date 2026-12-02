#!/usr/bin/env python3
"""Read-only inventory. Run under the same lock as deployment."""
import datetime
import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


os.chdir("/opt/erp")
lock = open(".deploy.lock", "a")
fcntl.flock(lock, fcntl.LOCK_SH)
registry = sys.argv[1].rstrip("/") + "/"
services = {"api-gateway", "erp-auth", "erp-item", "erp-inventory",
            "erp-procurement", "erp-sales", "erp-notification"}
ids = sorted(set(docker("image", "ls", "-aq", "--no-trunc").split()))
if not ids:
    sys.exit(0)
images = json.loads(docker("image", "inspect", *ids))
refs = {ref: img["Id"] for img in images for ref in (img["RepoTags"] or []) + (img["RepoDigests"] or [])}
containers = docker("ps", "-aq").split()
protected = set(docker("inspect", "-f", "{{.Image}}", *containers).split()) if containers else set()
for line in Path("deployed.env").read_text().splitlines():
    key, _, ref = line.partition("=")
    if key.endswith("_IMAGE"):
        protected.add(refs.get(ref, ref))
receipt = Path(".gateway-release")
if receipt.exists():
    for ref in receipt.read_text().split()[1:3]:
        protected.add(refs.get(ref, ref))
for ref, ident in refs.items():
    if ref.startswith("erp-rollback/"):
        protected.add(ident)
cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=7)
candidates = []
for img in images:
    owned = {ref.split("@")[0][len(registry):] for ref in img["RepoDigests"] or [] if ref.startswith(registry)}
    if not owned or not owned <= services or img["Id"] in protected:
        continue
    if any("erp-rollback/" + svc + ":" + pin not in refs for svc in owned for pin in ("accepted", "previous")):
        continue
    if any(not ref.startswith(registry) for ref in (img["RepoTags"] or []) + (img["RepoDigests"] or [])):
        continue
    created = datetime.datetime.strptime(img["Created"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    if created < cutoff:
        candidates.append(img["Id"])
print("Review candidates (created over 7 days ago):", len(candidates))
for ident in candidates:
    print(ident)
