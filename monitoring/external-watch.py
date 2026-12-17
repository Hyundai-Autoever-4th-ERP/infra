"""Lambda outside the ERP hosts. Poll only fixed public routes and store no response bodies."""
from datetime import datetime, timedelta, timezone
import http.client
import json
import os

KST = timezone(timedelta(hours=9))
FIRST_BACKUP_CHECK = datetime(2026, 12, 16, 20, 45, tzinfo=KST)
DB = "erp-trial-shared"
STATE = "/erp/monitoring/external-watch"
ROUTES = {
    "dev": [("ERP", "cog-erp", "/swagger-ui/index.html", b"swagger-ui"),
            ("Grafana", "cog-monitor", "/login", b"grafana")],
    "jenkins": [("Jenkins", "cog-jenkins", "/login", b"jenkins")],
}
LABELS = {"dev": "개발 EC2", "jenkins": "Jenkins EC2"}


def probe(host, path, marker):
    # HTTPSConnection verifies the certificate and never follows a redirect to another site.
    connection = http.client.HTTPSConnection(host + ".duckdns.org", timeout=4)
    try:
        connection.request("GET", path, headers={"Accept-Encoding": "identity"})
        response = connection.getresponse()
        return response.status == 200 and marker in response.read(131072).lower()
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def notify(sns, title, failed, now, demo=False):
    prefix = "[훈련] " if demo else ""
    subject = prefix + ("[ERP 장애] " if failed else "[ERP 복구] ") + title
    note = "알림 경로 확인용 모의 훈련입니다. 실제 장애는 발생하지 않았습니다." if demo else (
        "예정된 종료 시간 외에 중지를 확인했습니다. EC2 상태와 작업 이력을 확인하세요." if failed and title.endswith("EC2")
        else "두 번 연속 접속에 실패했습니다. 공개 주소와 서버 상태를 확인하세요." if failed
        else "외부 감시에서 정상 동작을 다시 확인했습니다.")
    sns.publish(TopicArn=os.environ["TOPIC"], Subject=subject,
                Message=f"{subject}\n{now:%Y-%m-%d %H:%M} (한국 시간)\n{note}")


def transition(state, notices, key, failed, limit):
    failures = state.setdefault("failures", {})
    old = failures.get(key, 0)
    if not failed:
        failures.pop(key, None)
        if old >= limit:
            notices.append((key, False))
    else:
        failures[key] = min(old + 1, limit)
        if old + 1 == limit:
            notices.append((key, True))


def hosts(ec2, state, notices, now):
    ids = json.loads(os.environ["HOSTS"])
    response = ec2.describe_instances(Filters=[dict(Name="instance-id", Values=list(ids.values()))])
    nodes = {node["InstanceId"]: node for r in response["Reservations"] for node in r["Instances"]}
    cutoff = now.replace(hour=21, minute=0, second=0, microsecond=0)
    if now < cutoff:
        cutoff -= timedelta(days=1)
    if state.get("cycle") != cutoff.isoformat():
        # Forget the last session without emitting false recoveries at the scheduled stop.
        state.update(cycle=cutoff.isoformat(), armed=[], failures={})
    checks = {}
    for key, routes in ROUTES.items():
        node = nodes.get(ids[key], {})
        running = node.get("State", {}).get("Name") == "running"
        if key not in state["armed"]:
            if not running or (now - cutoff < timedelta(minutes=30) and node["LaunchTime"] < cutoff):
                checks[key] = "idle"
                continue
            state["armed"].append(key)
        transition(state, notices, LABELS[key], not running, 1)
        if not running:
            checks[key] = "stopped"
            continue
        if now - node["LaunchTime"] < timedelta(minutes=5):
            checks[key] = "starting"
            continue
        checks[key] = "running"
        for label, host, path, marker in routes:
            ok = probe(host, path, marker)
            checks[label] = "ok" if ok else "failed"
            transition(state, notices, label + " HTTPS", not ok, 2)
    for key, routes in ROUTES.items():
        for label, *_ in routes:
            checks.setdefault(label, "skipped")
    return checks


def backup(rds, state, now):
    db, = rds.describe_db_instances(DBInstanceIdentifier=DB)["DBInstances"]
    status = db["DBInstanceStatus"]
    if status in ("starting", "stopping", "stopped"):
        state["paused"] = True
        return "skipped-" + status
    if status in ("available", "backing-up") and state.pop("paused", False):
        state["grace_until"] = int(now.timestamp()) + 3600
    if now < FIRST_BACKUP_CHECK:
        return "pending"
    if status not in ("available", "backing-up"):
        # An unexpected DB state must not keep publishing a healthy heartbeat.
        raise RuntimeError("RDS backup check unavailable")
    if db["BackupRetentionPeriod"] < 1:
        return "stale"
    snapshots = rds.describe_db_snapshots(DBInstanceIdentifier=DB, SnapshotType="automated")["DBSnapshots"]
    ready = [s["SnapshotCreateTime"] for s in snapshots if s["Status"] == "available"]
    restore = db.get("LatestRestorableTime")
    if not ready or now - max(ready) > timedelta(hours=30) or not restore or now - restore > timedelta(hours=1):
        return "starting" if now.timestamp() < state.get("grace_until", 0) else "stale"
    state.pop("grace_until", None)
    return "ok"


def watch(client, now):
    ssm = client("ssm")
    try:
        state = json.loads(ssm.get_parameter(Name=STATE)["Parameter"]["Value"])
    except ssm.exceptions.ParameterNotFound:
        state = {"version": "erp-external-watch-v1"}
    if state.get("version") != "erp-external-watch-v1":
        raise ValueError("Unexpected watchdog state")
    if now.timestamp() - state.get("last", 0) < 30:
        return {"duplicate": True}
    notices = []
    result = hosts(client("ec2"), state, notices, now)
    for title, failed in notices:
        notify(client("sns"), title, failed, now)
    # Keep host transitions even when the independent backup check cannot run.
    state["last"] = int(now.timestamp())
    state["checks"] = result
    result["backup"] = "error"
    try:
        result["backup"] = backup(client("rds"), state, now)
        if result["backup"] in ("ok", "stale"):
            state["backup_checked_at"] = state["last"]
    finally:
        ssm.put_parameter(Name=STATE, Type="String", Value=json.dumps(state, separators=(",", ":")), Overwrite=True)
    metrics = [dict(MetricName="ExternalWatchCompleted", Value=1)]
    if result["backup"] in ("ok", "stale"):
        metrics.append(dict(MetricName="BackupStale", Value=int(result["backup"] == "stale"),
                            Dimensions=[dict(Name="DBInstanceIdentifier", Value=DB)]))
    client("cloudwatch").put_metric_data(Namespace="ERP/Dev", MetricData=metrics)
    print(json.dumps(result))
    return result


def handler(event, context):
    import boto3
    from botocore.config import Config

    now = datetime.now(KST)
    config = Config(connect_timeout=2, read_timeout=4, retries={"total_max_attempts": 1})

    def client(name):
        return boto3.client(name, config=config)

    if event == {"action": "test-email"}:
        sns = client("sns")
        for failed in (True, False):
            notify(sns, "외부 감시", failed, now, demo=True)
        return {"demo": 2}
    if event != {"action": "watch"}:
        raise ValueError("Unknown check")
    return watch(client, now)
