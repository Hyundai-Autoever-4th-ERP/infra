"""EventBridge resumes this state machine every five minutes, including after an interrupted invocation."""
from datetime import datetime, timedelta, timezone
import json
import os
import re
import uuid

KST = timezone(timedelta(hours=9))
SOURCE = "erp-trial-shared"
PREFIX = "erp-dev-restore-"
STATE = "/erp/monitoring/restore-drill"
OWNER = "ERPDevRestoreDrill"
DOCUMENT = "ERPDevCheckRestoredDb"
FIRST = "202701"


class Drill:
    def __init__(self, client, now):
        self.rds, self.ssm, self.sns = (client(name) for name in ("rds", "ssm", "sns"))
        self.now = now
        self.epoch = int(now.timestamp())
        self.month = now.strftime("%Y%m")
        self.owner = os.environ["ACCOUNT"]
        self.dev = os.environ["DEV"]
        self.root = f"arn:aws:rds:ap-northeast-2:{self.owner}:"
        self.config = json.loads(os.environ["NETWORK"])

    def save(self, state, claim=False):
        path = STATE + "/claims/" + state["month"] if claim else STATE
        self.ssm.put_parameter(Name=path, Type="String", Overwrite=not claim, Value=json.dumps(state, separators=(",", ":")))

    def notify(self, state, message, final=False):
        if not final and self.epoch - state.get("warned_at", 0) < 3600:
            return
        self.sns.publish(TopicArn=os.environ["TOPIC"], Subject="[ERP 복원 검증] " + state["month"],
                         Message=f"{PREFIX}{state['month']} · {message}")
        if not final:
            state["warned_at"] = self.epoch
            self.save(state)

    def db(self, identifier):
        try:
            row, = self.rds.describe_db_instances(DBInstanceIdentifier=identifier)["DBInstances"]
            return row
        except self.rds.exceptions.DBInstanceNotFoundFault:
            return None

    def snapshot(self):
        online = self.ssm.describe_instance_information(Filters=[dict(Key="InstanceIds", Values=[self.dev])])
        if not any(i["InstanceId"] == self.dev and i["PingStatus"] == "Online" for i in online["InstanceInformationList"]):
            return None
        source = self.db(SOURCE)
        if (not source or source["DBInstanceStatus"] != "available" or source["Engine"] != "postgres"
                or source.get("StorageEncrypted") is not True):
            return None
        groups = sorted(group["VpcSecurityGroupId"] for group in source["VpcSecurityGroups"])
        if (source["DBSubnetGroup"]["DBSubnetGroupName"] != self.config["DBSubnetGroupName"]
                or groups != self.config["VpcSecurityGroupIds"]):
            raise RuntimeError("Development network changed. Review the deployment plan.")
        rows = self.rds.describe_db_snapshots(DBInstanceIdentifier=SOURCE, SnapshotType="automated")["DBSnapshots"]
        ready = [row for row in rows if row["Status"] == "available" and row["SnapshotType"] == "automated"
                 and row["DBInstanceIdentifier"] == SOURCE and row["Engine"] == "postgres" and row.get("Encrypted") is True
                 and row["DBSnapshotArn"].startswith(self.root + "snapshot:rds:" + SOURCE + "-")
                 and timedelta(0) <= self.now - row["SnapshotCreateTime"] <= timedelta(hours=30)]
        return max(ready, key=lambda row: row["SnapshotCreateTime"])["DBSnapshotArn"] if ready else None

    def tags(self, state):
        return {"ManagedBy": OWNER, "DrillMonth": state["month"], "DrillId": state["drill_id"]}

    def begin(self):
        if self.month < FIRST or not 10 <= self.now.hour < 17:
            return "outside-window"
        snapshot = self.snapshot()
        if not snapshot:
            return "waiting-for-source"
        name = PREFIX + self.month
        state = dict(owner=OWNER, month=self.month, arn=self.root+"db:"+name, drill_id=uuid.uuid4().hex,
                     started_at=self.epoch, phase="restoring", snapshot=snapshot)
        try:
            self.save(state, claim=True)
        except self.ssm.exceptions.ParameterAlreadyExists:
            return "already-claimed"
        if self.db(name):
            # No adoption of an instance created by someone else, even with the expected name.
            self.notify(state, "동일한 이름의 DB가 이미 있어 생성과 삭제를 모두 보류했습니다.", final=True)
            state["phase"] = "blocked"
            self.save(state)
            return "blocked"
        self.save(state)  # Never issue a restore unless cleanup has a durable ownership record.
        response = self.rds.restore_db_instance_from_db_snapshot(
            DBInstanceIdentifier=name, DBSnapshotIdentifier=snapshot, DBInstanceClass="db.t4g.micro",
            MultiAZ=False, PubliclyAccessible=False, DeletionProtection=False, BackupRetentionPeriod=0,
            Tags=[dict(Key=k, Value=v) for k, v in self.tags(state).items()], **self.config)
        state["resource_id"] = response["DBInstance"]["DbiResourceId"]
        self.save(state)
        return "restoring"

    def owned(self, state, db):
        if (db["DBInstanceArn"] != state["arn"] or db["DBInstanceIdentifier"] != PREFIX + state["month"]
                or not db.get("DbiResourceId") or state.get("resource_id", db["DbiResourceId"]) != db["DbiResourceId"]):
            return False
        tags = self.rds.list_tags_for_resource(ResourceName=state["arn"])["TagList"]
        return self.tags(state).items() <= {t["Key"]: t["Value"] for t in tags}.items()

    def cleanup(self, state, passed):
        if state["phase"] != "cleanup":
            state.update(phase="cleanup", passed=passed, cleanup_at=self.epoch)
            state.pop("warned_at", None)
            self.save(state)
        # Recheck the exact ARN, AWS resource ID and all ownership tags immediately before deletion.
        name = PREFIX + state["month"]
        db = self.db(name)
        if not db:
            return self.finish(state)
        if not self.owned(state, db):
            self.notify(state, "복원 DB 소유권을 확인할 수 없어 삭제를 보류했습니다. 태그와 작업 기록을 확인해 주세요.")
            return "unverified"
        if db["DBInstanceStatus"] != "deleting":
            self.rds.delete_db_instance(DBInstanceIdentifier=name, SkipFinalSnapshot=True, DeleteAutomatedBackups=True)
        if self.epoch - state["cleanup_at"] > 1800:
            self.notify(state, "임시 DB 삭제가 30분 넘게 지연되고 있습니다. 정리 상태를 확인해 주세요.")
        return "cleanup"

    def finish(self, state):
        passed = state.get("passed", False)
        message = ("실제 테이블 읽기 검증 성공, 임시 DB 삭제 확인." if passed
                   else "복원 또는 테이블 읽기 검증 실패. 임시 DB가 남아 있지 않습니다. 실행 기록을 확인해 주세요.")
        self.notify(state, message, final=True)
        state.update(phase="done", passed=passed, finished_at=self.epoch)
        self.save(state)
        return "done"

    def poll(self, state):
        if state["phase"] == "cleanup":
            return self.cleanup(state, state["passed"])
        age = self.epoch - state["started_at"]
        if age >= 90 * 60:
            return self.cleanup(state, False)
        db = self.db(PREFIX + state["month"])
        if not db:
            # A timeout following submission is ambiguous. Never create a second copy.
            if state["phase"] == "restoring" and age < 900:
                return "waiting-for-restore"
            return self.finish(state)
        if not self.owned(state, db):
            self.notify(state, "임시 DB의 소유권 확인에 실패했습니다. 연결과 삭제를 모두 중단했습니다.")
            return "unverified"
        if (db["PubliclyAccessible"] or db.get("StorageEncrypted") is not True
                or db["DBInstanceClass"] != "db.t4g.micro" or db["BackupRetentionPeriod"] != 0
                or sorted(g["VpcSecurityGroupId"] for g in db["VpcSecurityGroups"]) != self.config["VpcSecurityGroupIds"]
                or db["DBSubnetGroup"]["DBSubnetGroupName"] != self.config["DBSubnetGroupName"]
                or db["DBInstanceStatus"] in ("failed", "incompatible-restore", "incompatible-network")):
            return self.cleanup(state, False)
        if state["phase"] == "restoring":
            if db["DBInstanceStatus"] != "available":
                return "restoring"
            state.update(phase="checking", checking_at=self.epoch, resource_id=db["DbiResourceId"])
            self.save(state)
            result = self.ssm.send_command(DocumentName=DOCUMENT, DocumentVersion=os.environ["DOC_VERSION"],
                                           InstanceIds=[self.dev], Parameters={"Month": [state["month"]]}, TimeoutSeconds=180)
            state["command_id"] = result["Command"]["CommandId"]
            self.save(state)
            return "checking"
        if not state.get("command_id") or self.epoch - state["checking_at"] >= 900:
            return self.cleanup(state, False)
        try:
            result = self.ssm.get_command_invocation(CommandId=state["command_id"], InstanceId=self.dev)
        except self.ssm.exceptions.InvocationDoesNotExist:
            return "checking"
        if result["Status"] in ("Pending", "InProgress", "Delayed"):
            return "checking"
        passed = (result["Status"] == "Success" and result["ResponseCode"] == 0
                  and result["StandardOutputContent"].strip().splitlines()[-1:] == ["ERP_RESTORE_OK"])
        return self.cleanup(state, passed)

    def run(self, cleanup_only=False):
        try:
            state = json.loads(self.ssm.get_parameter(Name=STATE)["Parameter"]["Value"])
        except self.ssm.exceptions.ParameterNotFound:
            return "idle" if cleanup_only else self.begin()
        month = state["month"]
        if (state.get("owner") != OWNER or not re.fullmatch(r"20[0-9]{2}(0[1-9]|1[0-2])", month)
                or not FIRST <= month <= self.month or state["arn"] != self.root + "db:" + PREFIX + month
                or not re.fullmatch("[0-9a-f]{32}", state["drill_id"])):
            raise ValueError("Invalid restore ownership record")
        if state["phase"] in ("done", "blocked"):
            return state["phase"] if cleanup_only or month == self.month else self.begin()
        if state["phase"] not in ("restoring", "checking", "cleanup"):
            raise ValueError("Unknown drill phase")
        if cleanup_only and state["phase"] != "cleanup" and self.epoch - state["started_at"] < 90 * 60:
            return "idle"
        try:
            return self.poll(state)
        except Exception:
            self.notify(state, "임시 DB 삭제 실패. 5분 후 재시도합니다." if state["phase"] == "cleanup"
                        else "복원 점검이 중단되어 5분 후 재확인합니다. 제한 시간 초과 시 임시 DB를 정리합니다.")
            raise


def handler(event, context):
    import boto3
    from botocore.config import Config

    config = Config(connect_timeout=3, read_timeout=8, retries={"total_max_attempts": 1})
    drill = Drill(lambda name: boto3.client(name, config=config), datetime.now(KST))
    if event == {"action": "preview"}:
        operation = drill.rds.meta.service_model.operation_model("RestoreDBInstanceFromDBSnapshot")
        if "BackupRetentionPeriod" not in operation.input_shape.members:
            raise RuntimeError("Update the RDS SDK before running a restore")
        return {"month": drill.month, "first": FIRST, "source_ready": bool(drill.snapshot())}
    if event not in ({"action": "tick"}, {"action": "cleanup"}):
        raise ValueError("Unknown operation")
    phase = drill.run(cleanup_only=event["action"] == "cleanup")
    print(phase)
    return phase
