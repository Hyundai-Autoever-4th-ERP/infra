#!/usr/bin/env python3
"""Read-only ECR inventory. On the development EC2, --export-pins prints only image digests.
On an operator workstation, --pins FILE enables a conservative candidate preview.
Deleting by digest can remove tags created after a check. This tool never deletes.
"""
import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

REGION = "ap-northeast-2"
REGISTRY = re.compile(r"([0-9]{12})\.dkr\.ecr\.ap-northeast-2\.amazonaws\.com")
SERVICES = ("erp-auth", "erp-inventory", "erp-item", "erp-sales", "erp-procurement",
            "erp-notification", "api-gateway")
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
BUILD = re.compile(r"(manual-)?[a-f0-9]{40}-[0-9]+")
INDEXES = {"application/vnd.docker.distribution.manifest.list.v2+json", "application/vnd.oci.image.index.v1+json"}
IMAGES = {"application/vnd.docker.distribution.manifest.v2+json", "application/vnd.oci.image.manifest.v1+json"}
CONFIGS = {"application/vnd.docker.container.image.v1+json", "application/vnd.oci.image.config.v1+json"}
# ECR lastRecordedPullTime can lag by a day. Add a day to the 30-day policy.
MIN_AGE = 31 * 86400
MAX_PIN_AGE = 900


def run(*args):
    return subprocess.check_output(args, timeout=60, text=True, env={**os.environ, "AWS_PAGER": ""})


def setting(path, key):
    # Do not source credentials or print lines from host environment files.
    values = []
    for line in path.read_text().splitlines():
        name, _, raw = line.partition("=")
        if name.strip().removeprefix("export ") == key:
            value, = shlex.split(raw, comments=True)
            values.append(value)
    if len(values) > 1:
        raise ValueError("Repeated setting")
    return values[0] if values else None


def docker_images():
    ids = sorted(set(run("docker", "image", "ls", "-aq", "--no-trunc").split()))
    if not ids or not all(DIGEST.fullmatch(i) for i in ids):
        raise ValueError("Missing local image inventory")
    data = run("docker", "image", "inspect", "--format", "{{.Id}} {{json .RepoTags}} {{json .RepoDigests}}", *ids)
    by_tag, by_id = {}, {}
    for line in data.splitlines():
        ident, tags, digests = line.split()
        by_id[ident] = json.loads(digests) or []
        for tag in json.loads(tags) or []:
            by_tag[tag] = ident
    if set(by_id) != set(ids):
        raise ValueError("Incomplete local image inventory")
    return by_tag, by_id


def host_pins(root, registry, service, by_tag, by_id, receipts):
    name = "gateway" if service == "api-gateway" else service[4:]
    repo = registry + "/" + service + "@"

    def digest(ref):
        if not ref or not ref.startswith(repo) or not DIGEST.fullmatch(ref[len(repo):]):
            raise ValueError("Unresolved digest")
        return ref[len(repo):]

    key = name.upper() + "_IMAGE"
    pins = {"current": digest(setting(root / "deployed.env", key))}
    for slot in ("blue", "green"):
        pins[slot] = digest(setting(root / "blue-green/slots.env", f"BG_{name.upper()}_{slot.upper()}"))
    for label in ("accepted", "previous"):
        refs = by_id[by_tag[f"erp-rollback/{service}:{label}"]]
        pins[label] = sorted({digest(ref) for ref in refs if ref.startswith(repo)})
    # Retain every cached digest, including images of stopped containers.
    extra = {digest(ref) for refs in by_id.values() for ref in refs if ref.startswith(repo)}
    for path in [root / ".env", *root.glob(".before-blue-green.*/deployed.env")]:
        ref = setting(path, key)
        if ref and ref.startswith(repo):
            extra.add(digest(ref))
    if service == "api-gateway":
        extra.update(digest(ref) for ref in receipts if ref.startswith(repo))
    pins["cached"] = sorted(extra)
    protected(pins)
    return pins


def export_pins(root):
    with (root / ".deploy.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if not (root / "blue-green/enabled").exists() or (root / "blue-green/transition.json").exists():
            raise ValueError("Missing stable blue/green state")
        receipt = root / ".gateway-release"
        fields = receipt.read_text().split() if receipt.exists() else []
        if receipt.exists() and (len(fields) not in (4, 5) or fields[3] not in ("verified", "restored")):
            raise ValueError("Pending gateway release")
        registry = setting(root / "registry.env", "DEV_ECR_REGISTRY")
        if not REGISTRY.fullmatch(registry or ""):
            raise ValueError("Wrong registry")
        by_tag, by_id = docker_images()
        pins = {}
        for service in SERVICES:
            try:
                pins[service] = host_pins(root, registry, service, by_tag, by_id, fields[1:3])
            except (ValueError, KeyError):
                pins[service] = None
        return dict(registry=registry, observedAt=int(time.time()), repositories=pins)


def protected(pins):
    current = pins["current"]
    if current not in (pins["blue"], pins["green"]) or current not in pins["accepted"]:
        raise ValueError("Inconsistent deployment state")
    result = {current, pins["blue"], pins["green"]}
    for key in ("accepted", "previous", "cached"):
        if not isinstance(pins[key], list) or not pins[key]:
            raise ValueError("Incomplete rollback inventory")
        result.update(pins[key])
    if not all(DIGEST.fullmatch(d) for d in result):
        raise ValueError("Invalid pin")
    return result


def ecr(operation, account, service, *args):
    if operation not in ("describe-images", "batch-get-image") or service not in SERVICES:
        raise ValueError("Read-only ERP inventory")
    result = json.loads(run("aws", "ecr", operation, "--registry-id", account, "--region", REGION,
                            "--repository-name", service, "--output", "json", *args))
    if result.get("nextToken") or result.get("NextToken") or result.get("failures"):
        raise ValueError("Incomplete ECR response")
    return result


def children(account, service, indexes):
    refs = set()
    for offset in range(0, len(indexes), 100):
        batch = indexes[offset:offset+100]
        response = ecr("batch-get-image", account, service, "--image-ids", *("imageDigest=" + d for d in batch))
        seen = set()
        for item in response["images"]:
            data = json.loads(item["imageManifest"])
            if data["mediaType"] not in INDEXES or not data["manifests"]:
                raise ValueError("Unrecognized index")
            seen.add(item["imageId"]["imageDigest"])
            refs.update(child["digest"] for child in data["manifests"])
        if seen != set(batch) or not all(DIGEST.fullmatch(d) for d in refs):
            raise ValueError("Incomplete index")
    return refs


def timestamp(value):
    if isinstance(value, str):
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("Missing timezone")
        value = stamp.timestamp()
    if type(value) not in (float, int) or not value > 0:
        raise ValueError("Invalid timestamp")
    return value


def report(account, service, pins, now):
    details = ecr("describe-images", account, service, "--filter", "tagStatus=ANY")["imageDetails"]
    rows = {}
    counts = dict(auto=0, manual=0, other=0)
    untagged = set()
    for row in details:
        digest = row["imageDigest"]
        if (row["registryId"] != account or row["repositoryName"] != service
                or not DIGEST.fullmatch(digest) or digest in rows):
            raise ValueError("Ambiguous ECR inventory")
        rows[digest] = row
        tags = row.get("imageTags", [])
        if not tags:
            untagged.add(digest)
        for tag in tags:
            match = BUILD.fullmatch(tag)
            counts["other" if not match else "manual" if match[1] else "auto"] += 1
    summary = dict(images=len(rows), tags=counts, untagged=len(untagged), candidates=[])
    if not pins:
        return dict(summary, blocked="missing deployment or rollback pins")
    keep = protected(pins)
    if not keep <= rows.keys():
        return dict(summary, blocked="local digest absent from ECR")
    indexes, possible = [], set()
    cutoff = now - MIN_AGE
    for digest, row in rows.items():
        media = row.get("imageManifestMediaType")
        subject = row.get("subjectManifestDigest")
        if subject:
            keep.add(subject)
        if media in INDEXES:
            indexes.append(digest)
        elif media not in IMAGES:
            return dict(summary, blocked="unknown manifest")
        elif (digest in untagged and not subject and row.get("artifactMediaType") in CONFIGS
              and row.get("imageStatus", "ACTIVE") == "ACTIVE" and timestamp(row["imagePushedAt"]) <= cutoff
              and all(timestamp(row[k]) <= cutoff for k in ("lastRecordedPullTime", "lastActivatedAt")
                      if row.get(k) is not None)):
            possible.add(digest)
    possible.difference_update(keep)
    if untagged:
        linked = children(account, service, indexes)
        summary["referencedUntagged"] = len(untagged & linked)
        possible.difference_update(linked)
    return dict(summary, candidates=sorted(possible))


def check_freshness(snapshot):
    if snapshot is not None and not 0 <= time.time() - timestamp(snapshot["observedAt"]) <= MAX_PIN_AGE:
        raise ValueError("Stale host snapshot")


def preview(snapshot, services):
    check_freshness(snapshot)
    account = json.loads(run("aws", "sts", "get-caller-identity", "--region", REGION, "--output", "json"))["Account"]
    registry = f"{account}.dkr.ecr.{REGION}.amazonaws.com"
    if not REGISTRY.fullmatch(registry) or (snapshot and snapshot["registry"] != registry):
        raise ValueError("Account mismatch")
    reports = {}
    for service in services:
        now = int(time.time())
        pins = snapshot["repositories"][service] if snapshot else None
        reports[service] = report(account, service, pins, now)
    check_freshness(snapshot)
    return dict(mode="preview-only", registry=registry, minimumAgeDays=MIN_AGE // 86400, repositories=reports)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--export-pins", action="store_true", help="local EC2 inspection only, no AWS calls")
    mode.add_argument("--pins", type=Path, help="EC2 JSON snapshot from the last 15 minutes")
    parser.add_argument("--repository", choices=SERVICES, help="limit ECR preview to one repository")
    args = parser.parse_args()
    if args.export_pins:
        print(json.dumps(export_pins(Path("/opt/erp")), separators=(",", ":")))
    else:
        snapshot = json.loads(args.pins.read_text()) if args.pins else None
        print(json.dumps(preview(snapshot, (args.repository,) if args.repository else SERVICES), indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit("ECR preview stopped. Verify host state, AWS inventory and pin freshness. " + type(exc).__name__)
