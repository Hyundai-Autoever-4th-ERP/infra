#!/usr/bin/env python3
"""Check the public read APIs without persisting credentials, tokens or response data."""
import fcntl
import http.client
import json
import os
from pathlib import Path
import stat
import tempfile
import time

ERP = Path("/opt/erp")
STATE = Path("/var/lib/erp-business-probe/state.json")
METRICS = Path("/var/lib/erp-metrics/business.prom")
CHECKS = ("profile_login", "profile", "item", "notification", "admin_login", "users")


def request(path, *, login=None, token=None):
    # Do not follow redirects or forward the dedicated credentials through an environment proxy.
    conn = http.client.HTTPSConnection("cog-erp.duckdns.org", timeout=4)
    try:
        if login is not None:
            conn.request("POST", path, json.dumps(login).encode(), {"Content-Type": "application/json"})
        else:
            conn.request("GET", path, headers={"Authorization": "Bearer " + token})
        response = conn.getresponse()
        if response.status != 200:
            return response.status, None
        raw = response.read(262145)
        if len(raw) > 262144:
            return 200, None
        return 200, json.loads(raw)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return 0, None
    finally:
        conn.close()


def data(body):
    if (isinstance(body, dict) and body.get("success") is True
            and "error" in body and body["error"] is None):
        return body.get("data")
    return None


def text(row, *fields):
    return isinstance(row, dict) and all(isinstance(row.get(k), str) and row[k].strip() for k in fields)


def login(account, role, holds, now):
    path = ERP / "smoke-headers" / f"auth-{account}-login.json"
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                    or info.st_uid != os.geteuid() or info.st_size > 8192):
                return None
            credentials = json.load(f)
    except (OSError, ValueError, RecursionError):
        return None
    if not text(credentials, "employeeNumber", "password"):
        return None
    # A rejected password must not cause a new failed login on every timer tick.
    revision = [info.st_dev, info.st_ino, info.st_mtime_ns]
    hold = holds.get(account)
    if hold and hold["revision"] == revision and (not hold["until"] or hold["until"] > now):
        return None
    holds.pop(account, None)
    status, body = request("/api/auth/login", login=credentials)
    denied = isinstance(body, dict) and body.get("success") is False
    if status in (400, 401, 403, 422, 423, 429) or denied:
        holds[account] = {"revision": revision, "until": now + 3600 if status == 429 else 0}
        return None
    if isinstance(body, dict) and {"success", "data", "error"}.intersection(body):
        body = data(body)
    if (not text(body, "accessToken") or body.get("employeeNumber") != credentials["employeeNumber"]
            or body.get("role") != role or body.get("passwordChangeRequired") is True):
        return None
    token = body["accessToken"]
    if not token.isascii() or not token.isprintable() or " " in token:
        return None
    return token, credentials["employeeNumber"]


def user(row):
    return text(row, "employeeNumber", "role", "userStatus")


def page(domain, value):
    if not isinstance(value, dict) or not isinstance(value.get("content"), list):
        return False
    rows = value["content"]
    if domain == "users":
        return 1 <= len(rows) <= 20 and all(user(row) for row in rows)
    # The smoke request uses page=0 and size=1. No items or notifications is a valid result.
    for key in ("page", "size", "totalElements", "totalPages"):
        if type(value.get(key)) is not int or value[key] < 0:
            return False
    if (value["page"] != 0 or value["size"] != 1 or value["totalPages"] != value["totalElements"]
            or len(rows) != min(1, value["totalElements"])):
        return False
    if not rows:
        return True
    row = rows[0]
    if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] < 1:
        return False
    if domain == "item":
        return text(row, "sku", "name") and type(row.get("active")) is bool
    return text(row, "type", "summary", "createdAt")


def check(holds, now):
    results = {}
    staff = login("profile", "HQ_STAFF", holds, now)
    results["profile_login"] = bool(staff)
    if staff:
        token, employee = staff
        me = data(request("/api/users/me", token=token)[1])
        results["profile"] = (user(me) and me["employeeNumber"] == employee
                              and me["role"] == "HQ_STAFF" and me["userStatus"] == "ACTIVE")
        for domain, path in (("item", "/api/v1/items?size=1"), ("notification", "/api/v1/notifications?size=1")):
            results[domain] = page(domain, data(request(path, token=token)[1]))
    admin = login("admin", "ADMIN", holds, now)
    results["admin_login"] = bool(admin)
    if admin:
        users = data(request("/api/users?page=0&size=20", token=admin[0])[1])
        results["users"] = page("users", users)
    return results


def publish(path, content, mode):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        f.write(content)
        os.fchmod(f.fileno(), mode)
    os.replace(f.name, path)


def transition():
    if (ERP / "blue-green/enabled").exists():
        return (ERP / "blue-green/transition.json").exists()
    receipt = ERP / ".gateway-release"
    if receipt.exists():
        fields = receipt.read_text().split()
        return len(fields) < 4 or fields[3] not in ("verified", "restored")
    return False


def gauge(name, description, values):
    key = "erp_business_probe_" + name
    lines = [f"# HELP {key} {description}", f"# TYPE {key} gauge"]
    for check, value in values.items():
        label = '{check="' + check + '"}' if check else ""
        lines.append(f"{key}{label} {int(value)}")
    return "\n".join(lines) + "\n"


def main():
    # Deployment owns the same inode. A skipped tick must not overwrite the last real result.
    with (ERP / ".deploy.lock").open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if transition():
            return
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        holds = state.setdefault("holds", {})
        failures = state.setdefault("failures", {})
        results = check(holds, int(time.time()))
        # A failed login prevents dependent reads. Keep the prior streak until a real read succeeds.
        for name, ok in results.items():
            failures[name] = 0 if ok else failures.get(name, 0) + 1
        counts = {name: failures.get(name, 0) for name in CHECKS}
        paused = {name + "_login": name in holds for name in ("profile", "admin")}
        output = gauge("timestamp_seconds", "Unix time of the last completed probe.", {None: time.time()})
        output += gauge("success", "Check result, omitted for reads skipped after a login failure.", results)
        output += gauge("consecutive_failures", "Consecutive failed checks since last success.", counts)
        output += gauge("login_paused", "Whether another login attempt is on hold.", paused)
        publish(STATE, json.dumps(state), 0o600)
        publish(METRICS, output, 0o644)


if __name__ == "__main__":
    main()
