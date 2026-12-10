#!/usr/bin/env python3
"""Gateway/Item pilot. The host deploy-service entry point holds .deploy.lock."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path("blue-green")
JOURNAL = ROOT / "transition.json"
PINS = ROOT / "slots.env"
HOST_ROUTE = Path("/etc/nginx/erp-gateway-route.inc")
ITEM_ROUTE = ROOT / "item-routes/default.conf"
PORTS = {"blue": 8080, "green": 18080}
PREFIX = {"api-gateway": "gateway", "erp-item": "item"}
IMAGE_KEYS = {"api-gateway": "GATEWAY_IMAGE", "erp-item": "ITEM_IMAGE"}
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
    return ITEM_ROUTE, (
        "server {\n  listen 8082;\n  resolver 127.0.0.11 valid=5s ipv6=off;\n"
        f"  set $target item-{slot}:8082;\n  location / {{\n    proxy_pass http://$target;\n"
        f"    proxy_hide_header X-ERP-Item-Slot;\n    add_header X-ERP-Item-Slot {slot} always;\n  }}\n}}\n"
    )


def switch(service, slot):
    path, config = route(service, slot)
    write(path, config)
    if service == "api-gateway":
        run("nginx", "-t")
        run("systemctl", "reload", "nginx")
    else:
        run(*COMPOSE, "exec", "-T", "erp-item", "nginx", "-t")
        run(*COMPOSE, "exec", "-T", "erp-item", "nginx", "-s", "reload")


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


def readiness(service, slot):
    if service == "api-gateway":
        command = ["curl", "-fsS", "--max-time", "2", f"http://127.0.0.1:{PORTS[slot]}/actuator/health"]
    else:
        command = [*COMPOSE, "exec", "-T", "erp-item", "curl", "-fsS", "--max-time", "2",
                   f"http://item-{slot}:8082/actuator/health"]
    for _ in range(45):
        try:
            if json.loads(run(*command, capture=True)).get("status") == "UP":
                return
        except (subprocess.CalledProcessError, ValueError):
            pass
        time.sleep(2)
    raise RuntimeError(f"Readiness failed for {service} {slot}")


def probe(service, slot, public):
    check = "./check-dev-api.sh"
    if public:
        header = "X-ERP-Gateway-Slot" if service == "api-gateway" else "X-ERP-Item-Slot"
        path = "/swagger-ui/index.html" if service == "api-gateway" else "/docs/item"
        for _ in range(15):
            response = run("curl", "-fsS", "--max-time", "5", "-D", "-", "-o", "/dev/null",
                           "https://3.35.239.80" + path, capture=True)
            if f"{header}: {slot}".lower() in response.lower().splitlines():
                break
            time.sleep(1)
        else:
            raise RuntimeError(f"Public route did not reach {service} {slot}")
        run(check, service)
        if service == "erp-item":
            router = container("erp-item")
            run(check, service, "item-peer", "erp-item", "caller", container("erp-sales"),
                run("docker", "inspect", "-f", "{{.Image}}", router, capture=True))
    elif service == "api-gateway":
        run(check, service, env={**os.environ, "ERP_SMOKE_BASE": f"http://127.0.0.1:{PORTS[slot]}"})
    else:
        run(check, service, "item-peer", slot_name(service, slot), "router", container("erp-item"))


def finish(tx, commit):
    svc = tx["service"]
    live, idle = (tx["new"], tx["old"]) if commit else (tx["old"], tx["new"])
    ref = tx["image"] if commit else tx["previous"]
    # Persist intent before any side effect. A second call can resume cleanup.
    tx["phase"] = "accepting" if commit else "restoring"
    write(JOURNAL, json.dumps(tx))
    if image_of(slot_name(svc, live)) != ref:
        raise RuntimeError("Live slot image differs from the recorded release")
    switch(svc, live)
    probe(svc, live, True)
    # Old Nginx workers retain keep-alive requests and response streams after reload.
    for _ in range(45):
        command = ["ps", "-C", "nginx", "-o", "args="] if svc == "api-gateway" else [
            *COMPOSE, "exec", "-T", "erp-item", "ps", "-o", "args"]
        if "worker process is shutting down" not in run(*command, capture=True):
            break
        time.sleep(1)
    else:
        raise RuntimeError("Connections still draining; recheck to finish")
    pin(Path("deployed.env"), IMAGE_KEYS[svc], ref)
    if commit:
        run("docker", "tag", tx["previous"], f"erp-rollback/{svc}:previous")
        run("docker", "tag", ref, f"erp-rollback/{svc}:accepted")
    run(*COMPOSE, "stop", slot_name(svc, idle))
    JOURNAL.unlink()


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
            if tx["phase"] == "pending" and service == "api-gateway":
                try:
                    probe(service, tx["new"], True)
                except Exception:
                    finish(tx, False)
                    print("No pending release")
                    return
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
    probe(service, old, True)
    tx = dict(service=service, old=old, new=new, image=image, previous=previous, token=token, phase="preparing")
    write(JOURNAL, json.dumps(tx))
    try:
        pin(PINS, f"BG_{PREFIX[service].upper()}_{old.upper()}", previous)
        pin(PINS, f"BG_{PREFIX[service].upper()}_{new.upper()}", image)
        run(*COMPOSE, "up", "-d", "--no-deps", slot_name(service, new))
        if image_of(slot_name(service, new)) != image:
            raise RuntimeError("Candidate image mismatch")
        readiness(service, new)
        probe(service, new, False)
        switch(service, new)
        probe(service, new, True)
    except BaseException:
        finish(tx, False)
        raise
    if service == "api-gateway":
        tx["phase"] = "pending"
        write(JOURNAL, json.dumps(tx))
        print("Gateway switched; awaiting Swagger verification")
    else:
        finish(tx, True)


if __name__ == "__main__":
    if sys.argv[1:] == ["init"]:
        if JOURNAL.exists() or PINS.exists() or HOST_ROUTE.exists() or ITEM_ROUTE.exists():
            sys.exit("Bootstrap files already exist")
        write(PINS, "")
        for service in PREFIX:
            write(*route(service, "blue"))
    else:
        release(*sys.argv[1:])
