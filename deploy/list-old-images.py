#!/usr/bin/env python3
"""Preview old development images by default. Only the host timer uses --apply."""
import argparse
import datetime
import fcntl
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

SERVICES = {"api-gateway", "erp-auth", "erp-item", "erp-inventory",
            "erp-procurement", "erp-sales", "erp-notification"}
KEEP_DAYS = 7
MIN_MIB = 1536
MIN_INODES = 10000


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def check_space():
    # The Docker data root can be on a separate filesystem.
    root = docker("info", "--format", "{{.DockerRootDir}}")
    stats = os.statvfs(root)
    mib = stats.f_bavail * stats.f_frsize // (1024 * 1024)
    print(f"Docker {root}: available {mib} MiB / {stats.f_favail} inodes, "
          f"required {MIN_MIB} MiB / {MIN_INODES} inodes", flush=True)
    if mib < MIN_MIB or stats.f_favail < MIN_INODES:
        sys.exit("Insufficient space before pull. Check erp-dev-image-cleanup.service and disk capacity.")


def deployment_refs():
    if Path("blue-green/transition.json").exists():
        return None
    refs = set()
    receipt = Path(".gateway-release")
    if receipt.exists():
        fields = receipt.read_text().split()
        if len(fields) not in (4, 5) or fields[3] not in ("verified", "restored"):
            return None
        refs.update(fields[1:3] + fields[4:])

    files = [Path(".env"), Path("deployed.env")]
    slots = Path("blue-green/slots.env")
    if Path("blue-green/enabled").exists() or slots.exists():
        files.append(slots)
    files.extend(Path(".").glob(".before-blue-green.*/deployed.env"))
    for path in files:
        for line in path.read_text().splitlines():
            key, _, value = line.partition("=")
            key = key.strip()
            if not key.startswith("#") and key.endswith(("_IMAGE", "_BLUE", "_GREEN")):
                tokens = shlex.split(value, comments=True)
                if len(tokens) != 1 or "$" in tokens[0]:
                    sys.exit(f"Cannot resolve image pin in {path}. Keeping all images.")
                refs.add(tokens[0])
    return refs


def candidates(registry, pins):
    ids = sorted(set(docker("image", "ls", "-aq", "--no-trunc").split()))
    if not ids:
        return []
    images = json.loads(docker("image", "inspect", *ids))
    refs = {ref: img["Id"] for img in images
            for ref in (img["RepoTags"] or []) + (img["RepoDigests"] or [])}
    containers = docker("ps", "-aq", "--no-trunc").split()
    used = set(docker("container", "inspect", "-f", "{{.Image}}", *containers).split()) if containers else set()
    used.update(refs.get(pin, pin) for pin in pins)

    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=KEEP_DAYS)
    repos = {f"{registry}/{service}": service for service in SERVICES}
    result = []
    for img in images:
        ident = img["Id"]
        if ident in used or ident.split(":")[-1] in used or not img["RepoDigests"]:
            continue
        # Reject aliases outside the exact ECR allowlist, including all rollback tags.
        owners = {ref.split("@")[0] for ref in img["RepoDigests"]}
        owners.update(ref.rsplit(":", 1)[0] for ref in img["RepoTags"] or [])
        if len(owners) != 1 or not owners <= repos.keys():
            continue
        service = repos[owners.pop()]
        if any(f"erp-rollback/{service}:{pin}" not in refs for pin in ("accepted", "previous")):
            continue
        created = datetime.datetime.strptime(img["Created"][:19], "%Y-%m-%dT%H:%M:%S")
        if created.replace(tzinfo=datetime.timezone.utc) < cutoff:
            result.append((service, ident))
    return result


def clean(registry, apply):
    with open(".deploy.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Skipping cleanup during deployment")
            return
        pins = deployment_refs()
        if pins is None:
            print("Skipping cleanup until the pending release is resolved")
            return
        images = candidates(registry, pins)
        print(f"{'Apply' if apply else 'Dry run'}: {len(images)} unused ERP images older than {KEEP_DAYS} days")
        for service, ident in images:
            print(service, ident, flush=True)
            if apply:
                # No force. Docker must still reject a newly referenced image.
                docker("image", "rm", "--no-prune", ident)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("registry")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check-space", action="store_true")
    args = parser.parse_args()
    os.chdir("/opt/erp")
    if args.check_space:
        check_space()  # deploy-service.sh already holds the exclusive lock.
    else:
        clean(args.registry.rstrip("/"), args.apply)
