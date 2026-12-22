"""Lambda outside the ERP hosts. Poll only fixed public routes and store no response bodies."""
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
import socket
import ssl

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
JENKINS_STOP = "Jenkins EC2 예약 종료"
DATABASE = "개발 RDS"
HOST_MESSAGES = {
    LABELS["dev"]: ("상시 운영하는 개발 EC2가 실행 중이 아닙니다. EC2 상태와 작업 이력을 확인하세요.",
                    "개발 EC2가 다시 실행 중입니다."),
    LABELS["jenkins"]: ("Jenkins 운영 시간에 EC2가 실행 중이 아닙니다. 오전 9시 시작 일정과 EC2 상태를 확인하세요.",
                        "Jenkins EC2가 실행 중입니다."),
    JENKINS_STOP: ("오후 9시 종료 예정인 Jenkins EC2의 중지를 확인하지 못했습니다. 종료 일정과 EC2 상태를 확인하세요.",
                   "Jenkins EC2가 중지됐습니다."),
    DATABASE: ("상시 운영하는 개발 RDS가 중지됐거나 시작·중지 중입니다. DB 상태와 작업 이력을 확인하세요.",
               "개발 RDS가 다시 사용 가능한 상태입니다. 백업 상태는 별도로 확인하세요."),
}


def probe(host, path, marker):
    """Return a bounded diagnostic on failure. Never copy exceptions or HTTP bodies into SNS."""
    connection = http.client.HTTPSConnection(host + ".duckdns.org", timeout=4)
    stage = "연결"
    try:
        connection.connect()
        stage = "응답"
        connection.request("GET", path, headers={"Accept-Encoding": "identity"})
        response = connection.getresponse()
        if response.status != 200:
            return f"HTTP {response.status} 응답을 받았습니다. 해당 시각의 접속 로그를 확인하세요."
        if marker not in response.read(131072).lower():
            return "HTTP 200 응답에 예상한 화면 내용이 없습니다. 리다이렉트와 프록시 설정을 확인하세요."
        return None
    except socket.gaierror:
        return "DNS 조회에 실패했습니다. 공개 도메인의 주소와 DNS 응답을 확인하세요."
    except ssl.SSLCertVerificationError:
        return "TLS 인증서를 검증하지 못했습니다. 유효 기간과 도메인, 인증서 체인을 확인하세요."
    except ssl.SSLError:
        return "TLS 통신에 실패했습니다. HTTPS 설정과 Nginx 오류 로그를 확인하세요."
    except TimeoutError:
        return f"{stage} 시간이 초과됐습니다. HTTPS 경로와 서버 지연을 확인하세요."
    except ConnectionRefusedError:
        return "서버가 TCP 연결을 거부했습니다. 443 포트와 Nginx 상태를 확인하세요."
    except (OSError, http.client.HTTPException):
        return f"서버 {stage} 중 통신 오류가 발생했습니다. 네트워크와 Nginx 로그를 확인하세요."
    finally:
        connection.close()


def notify(sns, title, failed, now, demo=False, reason=None):
    prefix = "[훈련] " if demo else ""
    subject = prefix + ("[ERP 장애] " if failed else "[ERP 복구] ") + title
    if demo:
        note = "알림 경로 확인용 모의 훈련입니다. 실제 장애는 발생하지 않았습니다."
    elif title in HOST_MESSAGES:
        failure, recovery = HOST_MESSAGES[title]
        note = failure if failed else recovery
    elif failed:
        note = f"두 번 연속 접속에 실패했습니다.\n최근 점검 결과: {reason}"
    else:
        note = "외부 감시에서 정상 동작을 다시 확인했습니다."
    sns.publish(TopicArn=os.environ["TOPIC"], Subject=subject,
                Message=f"{subject}\n{now.astimezone(KST):%Y-%m-%d %H:%M} (한국 시간)\n{note}")


def transition(state, notices, key, failed, limit, reason=None):
    failures = state.setdefault("failures", {})
    old = failures.get(key, 0)
    if not failed:
        failures.pop(key, None)
        if old >= limit:
            notices.append((key, False, None))
    else:
        failures[key] = min(old + 1, limit)
        if old + 1 == limit:
            notices.append((key, True, reason))


def jenkins_schedule(status, state, notices, now):
    """Return a scheduled status or None when the normal running checks apply."""
    local = now.astimezone(KST)
    daytime = 9 <= local.hour < 21
    boundary = local.replace(hour=9 if daytime else 21, minute=0, second=0, microsecond=0)
    if local < boundary:
        boundary -= timedelta(days=1)
    if state.get("last", 0) < boundary.timestamp():
        # A schedule change does not prove that a fault from the previous window recovered.
        for title in (LABELS["jenkins"], "Jenkins HTTPS", JENKINS_STOP):
            state.get("failures", {}).pop(title, None)
    if local - boundary < timedelta(minutes=10):
        return "starting" if daytime else "idle"
    if not daytime:
        transition(state, notices, JENKINS_STOP, status != "stopped", 1)
        return "running" if status == "running" else "idle"
    return None


def hosts(ec2, state, notices, now):
    ids = json.loads(os.environ["HOSTS"])
    response = ec2.describe_instances(Filters=[dict(Name="instance-id", Values=list(ids.values()))])
    nodes = {node["InstanceId"]: node for r in response["Reservations"] for node in r["Instances"]}
    checks = {}
    for key, routes in ROUTES.items():
        node = nodes.get(ids[key], {})
        status = node.get("State", {}).get("Name")
        if key == "jenkins":
            planned = jenkins_schedule(status, state, notices, now)
            if planned is not None:
                checks[key] = planned
                continue
        running = status == "running"
        transition(state, notices, LABELS[key], not running, 1)
        if not running:
            checks[key] = "stopped"
            continue
        if now - node["LaunchTime"] < timedelta(minutes=5):
            checks[key] = "starting"
            continue
        checks[key] = "running"
        for label, host, path, marker in routes:
            reason = probe(host, path, marker)
            checks[label] = "failed" if reason else "ok"
            if reason:
                print(json.dumps({"target": label, "reason": reason}, ensure_ascii=False))
            transition(state, notices, label + " HTTPS", bool(reason), 2, reason)
    for key, routes in ROUTES.items():
        for label, *_ in routes:
            checks.setdefault(label, "skipped")
    return checks


def backup(rds, state, now, notices):
    db, = rds.describe_db_instances(DBInstanceIdentifier=DB)["DBInstances"]
    status = db["DBInstanceStatus"]
    if status in ("starting", "stopping", "stopped"):
        transition(state, notices, DATABASE, True, 1)
        state["paused"] = True
        return "skipped-" + status
    if status in ("available", "backing-up"):
        transition(state, notices, DATABASE, False, 1)
        if state.pop("paused", False):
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
    # Retire the shared v1 shutdown window without losing alarms or backup verification history.
    state.pop("cycle", None)
    state.pop("armed", None)
    notices = []
    result = hosts(client("ec2"), state, notices, now)
    # Keep host transitions even when the independent backup check cannot run.
    state["last"] = int(now.timestamp())
    state["checks"] = result
    result["backup"] = "error"
    try:
        result["backup"] = backup(client("rds"), state, now, notices)
        if result["backup"] in ("ok", "stale"):
            state["backup_checked_at"] = state["last"]
    finally:
        for title, failed, reason in notices:
            notify(client("sns"), title, failed, now, reason=reason)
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
