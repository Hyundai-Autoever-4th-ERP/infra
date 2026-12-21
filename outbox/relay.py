"""Deliver committed events for one service. Never log tokens, payloads or employee numbers."""
import base64
import hashlib
import hmac
import json
import logging
import os
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from threading import local
from collections import OrderedDict

import psycopg
from psycopg.rows import dict_row

ROUTES = {
    "sales": ("SO", {"SO_REQUESTED": "HQ_MANAGER", "SO_APPROVED": None, "SO_REJECTED": None,
                     "SO_SHIPPED": None, "SO_ARRIVED": None}),
    "procurement": ("PO", {"PO_CONFIRMED": None, "PO_RECEIVED": "HQ_STAFF"}),
    "inventory": ("STOCK", {"STOCK_LOW": "HQ_STAFF"}),
}

CLAIM = """
WITH candidate AS (
    SELECT event_id FROM public.notification_outbox
    WHERE status IN ('PENDING','RETRY','PROCESSING') AND next_attempt_at <= now()
    ORDER BY next_attempt_at, created_at, event_id
    LIMIT 1 FOR UPDATE SKIP LOCKED
)
UPDATE public.notification_outbox o
SET status='PROCESSING', attempt_count=attempt_count+1, next_attempt_at=now()+interval '90 seconds'
FROM candidate c WHERE o.event_id=c.event_id RETURNING o.*
"""


workers = ThreadPoolExecutor(max_workers=4)
connections = local()
# A restart loses only this optimization. The inbox still deduplicates by event and employee.
confirmed = OrderedDict()


def connect(jdbc):
    url = urlsplit(jdbc.removeprefix("jdbc:"))
    if url.scheme != "postgresql" or not url.hostname or not url.path.strip("/"):
        raise ValueError("Invalid database URL")
    return psycopg.connect(host=url.hostname, port=url.port or 5432, dbname=url.path.strip("/"),
                           user=os.environ["PGUSER"], password=os.environ["PGPASSWORD"],
                           application_name="notification-relay", connect_timeout=4,
                           options="-c statement_timeout=5000 -c lock_timeout=2000",
                           autocommit=True, row_factory=dict_row)


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def token(domain, key):
    claims = dict(sub="erp-" + domain, aud="erp-notification", role="NOTIFICATION_PUBLISHER",
                  tokenType="ACCESS", exp=int(time.time()) + 60)
    data = encode(b'{"alg":"HS256"}') + b"." + encode(json.dumps(claims).encode())
    return (data + b"." + encode(hmac.digest(key, data, hashlib.sha256))).decode()


def publish(domain, key, payload):
    conn = getattr(connections, "http", None)
    if conn is None:
        conn = connections.http = HTTPConnection("erp-notification", 8086, timeout=4)
    try:
        conn.request("POST", "/internal/notifications/events", json.dumps(payload).encode(),
                     {"Content-Type": "application/json", "Authorization": "Bearer " + token(domain, key)})
        with conn.getresponse() as response:
            if response.status != 202:
                raise HTTPError("/internal/notifications/events", response.status, "Unexpected status", None, None)
            result = json.load(response)
            receipt = result.get("data") or {}
            if (result.get("success") is not True
                    or receipt.get("accepted") is not True or receipt.get("eventId") != payload["eventId"]):
                raise ValueError("Invalid receipt")
    except Exception:
        conn.close()
        connections.http = None
        raise


def send_group(domain, key, event, targets):
    identity = (domain, event["event_id"], event["occurred_at"])
    sent = confirmed.get(identity, set()) if event["attempt_count"] > 1 else set()
    pending = [employee for employee in targets if employee not in sent]
    # Wait for every response in the batch before handling failures.
    for offset in range(0, len(pending), 4):
        batch = {}
        for employee in pending[offset:offset + 4]:
            payload = dict(eventId=event["event_id"], type=event["event_type"], recipientEmployeeNumber=employee,
                           sourceType=ROUTES[domain][0], sourceId=event["source_id"],
                           occurredAt=event["occurred_at"].isoformat())
            batch[employee] = workers.submit(publish, domain, key, payload)
        failure = None
        for employee, task in batch.items():
            try:
                task.result()
                sent.add(employee)
            except Exception as exc:
                failure = exc
        if failure:
            confirmed[identity] = sent
            if len(confirmed) > 128:
                confirmed.popitem(last=False)
            raise failure
    confirmed.pop(identity, None)


def recipients(db, event, role):
    if event["recipients"]:
        return event["recipients"]
    if role:
        with connect(os.environ["AUTH_DB_URL"]) as auth:
            rows = auth.execute("SELECT employee_number FROM public.notification_recipients "
                                "WHERE role=%s ORDER BY employee_number", (role,)).fetchall()
        targets = [r["employee_number"] for r in rows]
    else:
        targets = [event["recipient"]] if event["recipient"] else []
    if not targets:
        raise LookupError("No recipients")
    # Save the audience before the first POST, including when its response is lost.
    saved = db.execute("""UPDATE public.notification_outbox SET recipients=%s
                          WHERE event_id=%s AND attempt_count=%s AND status='PROCESSING'""",
                       (targets, event["event_id"], event["attempt_count"]))
    if not saved.rowcount:
        raise TimeoutError("Lease lost")
    return targets


def deliver(db, domain, key):
    event = db.execute(CLAIM).fetchone()
    # A successful empty poll also proves that the worker can reach its database.
    if poll_file := os.environ.get("RELAY_POLL_FILE"):
        try:
            Path(poll_file).touch()
        except OSError:
            # Health reporting must not strand an already claimed event.
            logging.warning("%s poll timestamp unavailable", domain)
    if not event:
        return False
    attempt = event["attempt_count"]
    status, error = "SENT", None
    try:
        targets = recipients(db, event, ROUTES[domain][1][event["event_type"]])
        send_group(domain, key, event, targets)
    except Exception as failure:
        status = "FAILED" if attempt >= 10 else "RETRY"
        error = type(failure).__name__ + str(getattr(failure, "code", ""))
        logging.warning("%s attempt=%d status=%s reason=%s", domain, attempt, status, error)
    db.execute("""UPDATE public.notification_outbox SET status=%s, last_error=%s,
                  next_attempt_at=now()+make_interval(secs => %s)
                  WHERE event_id=%s AND attempt_count=%s AND status='PROCESSING'""",
               (status, error, min(300, 2 ** min(attempt, 9)), event["event_id"], attempt))
    return True


if __name__ == "__main__":
    service = os.environ["DOMAIN"]
    secret = os.environ["PUBLISHER_KEY"].encode()
    if service not in ROUTES or len(secret) < 32:
        raise SystemExit("Check DOMAIN and PUBLISHER_KEY")
    while True:
        try:
            with connect(os.environ["DOMAIN_DB_URL"]) as conn:
                while True:
                    if not deliver(conn, service, secret):
                        time.sleep(2)
        except psycopg.Error as exc:
            logging.error("%s database unavailable: %s", service, type(exc).__name__)
            time.sleep(10)
