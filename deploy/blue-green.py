#!/usr/bin/env python3
"""The host deploy-service entry point holds .deploy.lock during slot transitions."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from slot_check import inspect_slot

ROOT = Path("blue-green")
JOURNAL = ROOT / "transition.json"
PINS = ROOT / "slots.env"
HOST_ROUTE = Path("/etc/nginx/erp-gateway-route.inc")
ITEM_ROUTE = ROOT / "item-routes/default.conf"
PORTS = {"blue": 8080, "green": 18080}
DOMAIN_PORTS = {"auth": 8081, "item": 8082, "inventory": 8083, "procurement": 8084,
                "sales": 8085, "notification": 8086}
PREFIX = {"api-gateway": "gateway", **{"erp-" + name: name for name in DOMAIN_PORTS}}
IMAGE_KEYS = {service: name.upper() + "_IMAGE" for service, name in PREFIX.items()}
ROUTER = "domain-router"
SLOT_INTERVAL = 0.25
STABLE_READS = 3
SLOT_ATTEMPTS = 15
COMPOSE = ["docker", "compose", "--env-file", ".env", "--env-file", "deployed.env",
           "--env-file", str(PINS), "-f", "compose.dev.yaml", "-f", "compose.blue-green.yaml"]


def run(*args, capture=False, env=None):
    result = subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE if capture else None,
                            env=env)
    return result.stdout.strip() if capture else None


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(stream.name, path.stat().st_mode & 0o777 if path.exists() else 0o644)
    os.replace(stream.name, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def pin(path, key, value):
    lines = path.read_text().splitlines() if path.exists() else []
    write(path, "\n".join([line for line in lines if not line.startswith(key + "=")] + [key + "=" + value]) + "\n")


def route(service, slot):
    if service == "api-gateway":
        return HOST_ROUTE, f"proxy_pass http://127.0.0.1:{PORTS[slot]};\nadd_header X-ERP-Gateway-Slot {slot} always;\n"
    domain = PREFIX[service]
    port = DOMAIN_PORTS[domain]
    header = f"X-ERP-{domain.title()}-Slot"
    if domain == "notification":
        # Each inbound and outbound network pair preserves the original caller identity.
        servers = [(f"notify-in-{caller}", f"{domain}-{slot}-from-{caller}")
                   for caller in ("gateway", "procurement", "inventory", "sales")]
    else:
        listener = "item-ingress" if domain == "item" else "domain-ingress"
        servers = [(listener, f"{domain}-{slot}")]
    config = ""
    for listener, upstream in servers:
        config += (f"server {{\n  listen {listener}:{port};\n  resolver 127.0.0.11 valid=5s ipv6=off;\n"
                   f"  set $target {upstream}:{port};\n  location / {{\n    proxy_pass http://$target;\n"
                   f"    proxy_hide_header {header};\n    add_header {header} {slot} always;\n  }}\n}}\n")
    path = ITEM_ROUTE if domain == "item" else ITEM_ROUTE.with_name(domain + ".conf")
    return path, config


def switch(service, slot):
    path, config = route(service, slot)
    write(path, config)
    if service == "api-gateway":
        run("nginx", "-t")
        run("systemctl", "reload", "nginx")
    else:
        run(*COMPOSE, "exec", "-T", ROUTER, "nginx", "-t")
        run(*COMPOSE, "exec", "-T", ROUTER, "nginx", "-s", "reload")
    # The reload command can finish while old workers are still accepting requests.
    time.sleep(SLOT_INTERVAL)


def active(service):
    for slot in PORTS:
        path, expected = route(service, slot)
        if path.read_text() == expected:
            return slot
    raise RuntimeError(f"Unrecognized route for {service}")


def container(name):
    cid = run(*COMPOSE, "ps", "-q", name, capture=True)
    if not cid:
        raise RuntimeError(f"{name} is not running")
    return cid


def slot_name(service, slot):
    return PREFIX[service] + "-" + slot


def image_of(name):
    return run("docker", "inspect", "-f", "{{.Config.Image}}", container(name), capture=True)


def candidate_address(service, slot):
    domain = PREFIX[service]
    name = slot_name(service, slot)
    if domain == "notification":
        name += "-from-gateway"
    return f"{name}:{DOMAIN_PORTS[domain]}"


def readiness(service, slot):
    if service == "api-gateway":
        command = ["curl", "-fsS", "--max-time", "2", f"http://127.0.0.1:{PORTS[slot]}/actuator/health"]
    else:
        command = [*COMPOSE, "exec", "-T", ROUTER, "curl", "-fsS", "--max-time", "2",
                   f"http://{candidate_address(service, slot)}/actuator/health"]
    for _ in range(45):
        try:
            if json.loads(run(*command, capture=True)).get("status") == "UP":
                return
        except (subprocess.CalledProcessError, ValueError):
            pass
        time.sleep(2)
    raise RuntimeError(f"Readiness failed for {service} {slot}")


class PublicDNSUnavailable(RuntimeError):
    """The public check did not reach the server."""


def wait_for_public_slot(url, header, slot):
    request = inspect_slot("", header).describe("GET", url, header, slot)
    dns_failures = 0
    streak = 0
    for attempt in range(1, SLOT_ATTEMPTS + 1):
        try:
            # A separate curl process opens a fresh connection for each observation.
            response = run("curl", "-q", "-sS", "--max-time", "5", "-D", "-", "-o", "/dev/null",
                           "-w", "%{http_code}", url, capture=True)
        except subprocess.CalledProcessError as error:
            if error.returncode == 6:
                dns_failures += 1
                reason = f"{request} phase=dns curl exit 6 ({dns_failures}/3)"
                if dns_failures >= 3:
                    raise PublicDNSUnavailable(reason) from error
            elif error.returncode in (7, 28, 52, 56):
                reason = f"{request} curl exit {error.returncode}"
            else:
                raise
        else:
            headers, status = response.rsplit("\n", 1)
            observation = inspect_slot(headers, header)
            reason = f"HTTP {status} " + observation.describe("GET", url, header, slot)
            if status == "200":
                if observation.matches(slot):
                    streak += 1
                    if streak == STABLE_READS:
                        print(f"Slot stable {header} {slot} consecutive={streak} attempts={attempt}", flush=True)
                        return
                    if attempt < SLOT_ATTEMPTS:
                        time.sleep(SLOT_INTERVAL)
                    continue
                if observation.actual not in ("blue", "green"):
                    raise RuntimeError(reason)
            elif status not in ("502", "503", "504"):
                raise RuntimeError(reason)
        streak = 0
        print(f"Slot check {attempt}/{SLOT_ATTEMPTS}: {reason}", file=sys.stderr, flush=True)
        if attempt < SLOT_ATTEMPTS:
            time.sleep(1)
    raise RuntimeError(f"{header} did not stabilize on {slot}: consecutive={streak}/{STABLE_READS} {reason}")


def probe(service, slot, public, allow_empty_sales=False):
    check = "./check-dev-api.sh"
    smoke_env = {**os.environ, "ERP_EXPECT_EMPTY_SALES": "true" if allow_empty_sales else "false"}
    domain = PREFIX[service]
    if public:
        header = f"X-ERP-{domain.title()}-Slot"
        path = "/swagger-ui/index.html" if service == "api-gateway" else f"/docs/{domain}"
        base = smoke_env.get("ERP_SMOKE_BASE") or "https://cog-erp.duckdns.org"
        wait_for_public_slot(base.rstrip("/") + path, header, slot)
        try:
            run(check, service, env={**smoke_env, "ERP_SMOKE_EXPECTED_SLOT": slot})
            if service == "erp-item":
                router = container(ROUTER)
                sales = slot_name("erp-sales", active("erp-sales"))
                run(check, service, "item-peer", "erp-item", "caller", container(sales),
                    run("docker", "inspect", "-f", "{{.Image}}", router, capture=True))
        except subprocess.CalledProcessError as error:
            if error.returncode == 75:
                raise PublicDNSUnavailable(f"{service}: DNS unavailable during public API check") from error
            raise
    elif service == "api-gateway":
        run(check, service, env={**smoke_env, "ERP_SMOKE_BASE": f"http://127.0.0.1:{PORTS[slot]}"})
    elif service == "erp-item":
        run(check, service, "item-peer", slot_name(service, slot), "router", container(ROUTER))
    else:
        run(check, service, "candidate", candidate_address(service, slot), container(ROUTER), env=smoke_env)


def check_initial_slots():
    # After migration all containers start together. Retry health GETs, never a batch of logins.
    time.sleep(SLOT_INTERVAL)
    for service in PREFIX:
        readiness(service, "blue")
    for service in PREFIX:
        allow_empty = service == "erp-sales" and os.getenv("ERP_EXPECT_EMPTY_SALES") == "true"
        probe(service, "blue", True, allow_empty)


def sales_has_empty_spec(slot):
    body = run(*COMPOSE, "exec", "-T", ROUTER, "curl", "-fsS", "--max-time", "10",
               f"http://{candidate_address('erp-sales', slot)}/v3/api-docs", capture=True)
    spec = json.loads(body)
    if not spec.get("openapi") or not isinstance(spec.get("paths"), dict):
        raise RuntimeError("Invalid OpenAPI document from live Sales")
    return not spec["paths"]


def finish(tx, commit, *, already_switched=False):
    svc = tx["service"]
    live, idle = (tx["new"], tx["old"]) if commit else (tx["old"], tx["new"])
    ref = tx["image"] if commit else tx["previous"]
    # Persist intent before any side effect. A second call can resume cleanup.
    tx["phase"] = "accepting" if commit else "restoring"
    write(JOURNAL, json.dumps(tx))
    if image_of(slot_name(svc, live)) != ref:
        raise RuntimeError("Live slot image differs from the recorded release")
    # Only the uninterrupted domain deployment has already switched under this lock.
    # Reloading again here can close Gateway connections during the final login.
    if not already_switched:
        switch(svc, live)
    probe(svc, live, True, tx.get("allow_empty_sales", False))
    # Old Nginx workers retain keep-alive requests and response streams after reload.
    for _ in range(45):
        command = ["ps", "-C", "nginx", "-o", "args="] if svc == "api-gateway" else [
            *COMPOSE, "exec", "-T", ROUTER, "ps", "-o", "args"]
        if "worker process is shutting down" not in run(*command, capture=True):
            break
        time.sleep(1)
    else:
        raise RuntimeError("Connections still draining; recheck to finish")
    pin(Path("deployed.env"), IMAGE_KEYS[svc], ref)
    if commit:
        # A same-digest slot exercise must preserve the previous distinct release.
        if tx["previous"] != ref:
            run("docker", "tag", tx["previous"], f"erp-rollback/{svc}:previous")
        run("docker", "tag", ref, f"erp-rollback/{svc}:accepted")
    run(*COMPOSE, "stop", slot_name(svc, idle))
    JOURNAL.unlink()
    if commit and Path("/var/lib/erp-metrics").is_dir():
        # The release is already accepted. A monitoring failure must never roll back a healthy slot.
        try:
            write(Path("/var/lib/erp-metrics") / f"deploy-{svc}.prom",
                  f'erp_deploy_timestamp_seconds{{service="{svc}",slot="{live}"}} {int(time.time())}\n')
        except OSError:
            print("Could not record deployment timestamp", file=sys.stderr)


def check_capacity(service):
    # Configure this from a measured cold start plus headroom for the serving JVMs.
    minimum = int((ROOT / (service + ".min-available-mib")).read_text())
    if minimum <= 0:
        raise ValueError("A positive cold-start memory budget is required")
    fields = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    available = int(fields["MemAvailable"].split()[0]) // 1024
    if available < minimum:
        raise RuntimeError(f"{service}: {available} MiB available, {minimum} MiB required")


def release(service, image, operation, token):
    tx = json.loads(JOURNAL.read_text()) if JOURNAL.exists() else None
    if operation == "pending":
        if tx:
            if tx["service"] != service:
                raise RuntimeError("Another service owns the transition: " + tx["service"])
            if tx["phase"] == "checking" or (tx["phase"] == "pending" and service == "api-gateway"):
                if tx["phase"] == "checking":
                    if active(service) != tx["new"] or image_of(slot_name(service, tx["new"])) != tx["image"]:
                        raise RuntimeError("Live slot differs from the release awaiting DNS recheck")
                try:
                    probe(service, tx["new"], True, tx.get("allow_empty_sales", False))
                except PublicDNSUnavailable:
                    raise
                except Exception:
                    finish(tx, False)
                    print("No pending release")
                    return
                if service != "api-gateway":
                    finish(tx, True, already_switched=True)
                    print("No pending release")
                    return
                if tx["phase"] != "pending":
                    tx["phase"] = "pending"
                    write(JOURNAL, json.dumps(tx))
                print("PENDING", tx["image"].split("@")[1], tx["token"])
                return
            finish(tx, tx["phase"] == "accepting")
        print("No pending release")
        return
    if operation in ("verify", "rollback"):
        if not tx or (tx["service"], tx["image"], tx["token"]) != (service, image, token):
            raise RuntimeError("Stale release receipt")
        if operation == "verify" and tx["phase"] not in ("pending", "accepting"):
            raise RuntimeError("Release has not passed its checks")
        finish(tx, operation == "verify")
        return
    if operation != "deploy" or tx:
        raise RuntimeError("Reconcile the outstanding transition before deploying")
    check_capacity(service)
    old = active(service)
    new = "green" if old == "blue" else "blue"
    previous = image_of(slot_name(service, old))
    # Sales may initially serve only health and an empty OpenAPI document.
    # Its replacement must implement the business check as soon as the live service does.
    allow_empty_sales = service == "erp-sales" and sales_has_empty_spec(old)
    probe(service, old, True, allow_empty_sales)
    tx = dict(service=service, old=old, new=new, image=image, previous=previous,
              token=token, phase="preparing", allow_empty_sales=allow_empty_sales)
    write(JOURNAL, json.dumps(tx))
    try:
        pin(PINS, f"BG_{PREFIX[service].upper()}_{old.upper()}", previous)
        pin(PINS, f"BG_{PREFIX[service].upper()}_{new.upper()}", image)
        run(*COMPOSE, "up", "-d", "--no-deps", slot_name(service, new))
        if image_of(slot_name(service, new)) != image:
            raise RuntimeError("Candidate image mismatch")
        readiness(service, new)
        probe(service, new, False, allow_empty_sales)
        switch(service, new)
    except BaseException:
        finish(tx, False)
        raise
    try:
        probe(service, new, True, allow_empty_sales)
    except PublicDNSUnavailable:
        # Both slots stay available. A fresh public check is required before acceptance.
        tx["phase"] = "checking"
        write(JOURNAL, json.dumps(tx))
        option = "RECHECK_GATEWAY" if service == "api-gateway" else "RECOVER_DOMAIN"
        print(f"DNS unavailable after switch. Run {option} for {service}.", file=sys.stderr)
        raise
    except BaseException:
        finish(tx, False)
        raise
    if service == "api-gateway":
        tx["phase"] = "pending"
        write(JOURNAL, json.dumps(tx))
        print("Gateway switched; awaiting Swagger verification")
    else:
        finish(tx, True, already_switched=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["init"]:
        configs = [route(service, "blue")[0] for service in PREFIX]
        if any(path.exists() for path in [JOURNAL, PINS, *configs]):
            sys.exit("Bootstrap files already exist")
        write(PINS, "")
        for service in PREFIX:
            write(*route(service, "blue"))
    elif sys.argv[1:] == ["check-initial"]:
        check_initial_slots()
    else:
        release(*sys.argv[1:])
