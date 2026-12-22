"""Offline lifecycle tests. Fake RDS/SSM clients reject any operation on an unexpected identifier."""
from datetime import datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch


def load(module):
    path = Path(__file__).resolve().parents[2] / "monitoring/aws" / (module + ".py")
    spec = importlib.util.spec_from_file_location(module, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


code, setup = load("restore-drill"), load("restore-setup")
ACCOUNT = "123456789012"
TOPIC = f"arn:aws:sns:ap-northeast-2:{ACCOUNT}:erp-dev-monitoring-alerts"
ROOT = f"arn:aws:rds:ap-northeast-2:{ACCOUNT}:"
NET = dict(DBSubnetGroupName="existing", VpcSecurityGroupIds=["sg-private"],
           DBParameterGroupName="default.postgres16", OptionGroupName="default:postgres-16")
NOW = datetime(2027, 1, 5, 11, 0, tzinfo=code.KST)
NAME = "erp-dev-restore-202701"
DEV = "i-abc123"


class Lifecycle(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, ACCOUNT=ACCOUNT, TOPIC=TOPIC, DEV=DEV, DOC_VERSION="2", NETWORK=json.dumps(NET))
        env.start()
        self.addCleanup(env.stop)
        self.ssm, self.rds, self.sns = Mock(), Mock(), Mock()
        self.parameters, self.temp = {}, None
        self.source = dict(StorageEncrypted=True, DBInstanceIdentifier=code.SOURCE, DBInstanceStatus="available", Engine="postgres",
                           VpcSecurityGroups=[dict(VpcSecurityGroupId="sg-private")],
                           DBSubnetGroup=dict(DBSubnetGroupName="existing"))
        self.snapshot = dict(Encrypted=True, Status="available", Engine="postgres", SnapshotType="automated", SnapshotCreateTime=NOW,
                             DBInstanceIdentifier=code.SOURCE, DBSnapshotArn=ROOT+"snapshot:rds:"+code.SOURCE+"-test")
        self.ssm.exceptions.ParameterNotFound = KeyError
        self.ssm.exceptions.ParameterAlreadyExists = FileExistsError
        self.ssm.exceptions.InvocationDoesNotExist = LookupError
        self.ssm.get_parameter.side_effect = lambda Name: dict(Parameter=dict(Value=self.parameters[Name]))
        self.ssm.put_parameter.side_effect = self.write
        self.ssm.describe_instance_information.return_value = dict(InstanceInformationList=[dict(InstanceId=DEV, PingStatus="Online")])
        self.ssm.send_command.return_value = dict(Command=dict(CommandId="abc"))
        self.ssm.get_command_invocation.return_value = dict(Status="Success", ResponseCode=0,
                                                           StandardOutputContent="ERP_RESTORE_OK\n")
        self.rds.exceptions.DBInstanceNotFoundFault = FileNotFoundError
        self.rds.describe_db_instances.side_effect = self.describe
        self.rds.describe_db_snapshots.return_value = dict(DBSnapshots=[self.snapshot])
        self.rds.restore_db_instance_from_db_snapshot.side_effect = self.restore

    def write(self, Name, Type, Value, Overwrite):
        self.assertEqual(Type, "String")
        self.assertTrue(Name == code.STATE or Name.startswith(code.STATE + "/claims/"))
        if Name in self.parameters and not Overwrite:
            raise FileExistsError
        self.parameters[Name] = Value

    def describe(self, DBInstanceIdentifier):
        if DBInstanceIdentifier == code.SOURCE:
            return dict(DBInstances=[self.source])
        self.assertEqual(DBInstanceIdentifier, NAME)
        if not self.temp:
            raise FileNotFoundError
        return dict(DBInstances=[self.temp])

    def restore(self, **request):
        self.assertEqual(request["DBInstanceIdentifier"], NAME)
        self.assertEqual(self.state()["phase"], "restoring")
        self.assertFalse(request["PubliclyAccessible"] or request["MultiAZ"] or request["DeletionProtection"])
        self.assertEqual(request["DBInstanceClass"], "db.t4g.micro")
        self.assertEqual(request["BackupRetentionPeriod"], 0)
        for key, value in NET.items():
            self.assertEqual(request[key], value)
        self.temp = dict(self.source, DBInstanceIdentifier=NAME, DBInstanceArn=ROOT+"db:"+NAME,
                         DbiResourceId="db-123", DBInstanceClass="db.t4g.micro", DBInstanceStatus="creating",
                         PubliclyAccessible=False, BackupRetentionPeriod=0)
        self.rds.list_tags_for_resource.return_value = dict(TagList=request["Tags"])
        return dict(DBInstance=self.temp)

    def state(self):
        return json.loads(self.parameters[code.STATE])

    def tick(self, minutes=0, cleanup=False):
        clients = {"rds": self.rds, "ssm": self.ssm, "sns": self.sns}
        return code.Drill(clients.get, NOW + timedelta(minutes=minutes)).run(cleanup)

    def ready(self):
        self.assertEqual(self.tick(), "restoring")
        self.assertEqual(self.tick(5), "restoring")
        self.temp["DBInstanceStatus"] = "available"
        self.assertEqual(self.tick(10), "checking")

    def test_december_and_idle_cleanup_never_start_resources(self):
        self.assertEqual(self.tick(-31*1440), "outside-window")
        self.assertEqual(self.tick(7*60), "outside-window")
        self.assertEqual(self.tick(cleanup=True), "idle")
        self.rds.restore_db_instance_from_db_snapshot.assert_not_called()
        self.ssm.put_parameter.assert_not_called()

    def test_offline_and_old_or_manual_snapshots_wait_without_claim(self):
        self.source["DBInstanceStatus"] = "stopped"
        self.assertEqual(self.tick(), "waiting-for-source")
        self.source["DBInstanceStatus"] = "available"
        self.snapshot["SnapshotType"] = "manual"
        self.assertEqual(self.tick(), "waiting-for-source")
        self.snapshot["SnapshotType"] = "automated"
        self.snapshot["SnapshotCreateTime"] = NOW - timedelta(hours=31)
        self.assertEqual(self.tick(), "waiting-for-source")
        self.ssm.put_parameter.assert_not_called()

    def test_restore_verify_delete_confirm_and_no_second_restore(self):
        self.ready()
        self.ssm.send_command.assert_called_once_with(DocumentName="ERPDevCheckRestoredDb", DocumentVersion="2",
                                                      InstanceIds=[DEV], Parameters={"Month": ["202701"]}, TimeoutSeconds=180)
        self.assertEqual(self.tick(15), "cleanup")
        self.rds.delete_db_instance.assert_called_once_with(DBInstanceIdentifier=NAME, SkipFinalSnapshot=True,
                                                            DeleteAutomatedBackups=True)
        self.sns.publish.assert_not_called()
        self.temp = None
        self.assertEqual(self.tick(20), "done")
        self.assertTrue(self.state()["passed"])
        self.assertEqual(self.tick(25), "done")
        self.sns.publish.assert_called_once()
        del self.parameters[code.STATE]
        self.assertEqual(self.tick(30), "already-claimed")
        self.rds.restore_db_instance_from_db_snapshot.assert_called_once()

    def test_success_exit_without_marker_fails_and_cleans_up(self):
        self.ready()
        self.ssm.get_command_invocation.return_value["StandardOutputContent"] = "other"
        self.assertEqual(self.tick(15), "cleanup")
        self.assertFalse(self.state()["passed"])
        self.rds.delete_db_instance.assert_called_once()

    def test_ambiguous_submission_reconciles_by_tags_without_resubmission(self):
        def ambiguous(**request):
            self.restore(**request)
            raise TimeoutError
        self.rds.restore_db_instance_from_db_snapshot.side_effect = ambiguous
        with self.assertRaises(TimeoutError):
            self.tick()
        self.temp["DBInstanceStatus"] = "available"
        self.assertEqual(self.tick(5), "checking")
        self.assertEqual(self.tick(10), "cleanup")
        self.rds.restore_db_instance_from_db_snapshot.assert_called_once()

    def test_no_data_query_on_unencrypted_or_public_db(self):
        self.snapshot["Encrypted"] = False
        self.assertEqual(self.tick(), "waiting-for-source")
        self.snapshot["Encrypted"] = True
        self.tick()
        self.temp.update(PubliclyAccessible=True, DBInstanceStatus="available")
        self.assertEqual(self.tick(5), "cleanup")
        self.ssm.send_command.assert_not_called()
        self.rds.delete_db_instance.assert_called_once()

    def test_preexisting_collision_is_never_adopted(self):
        self.temp = dict(self.source)
        self.assertEqual(self.tick(), "blocked")
        self.rds.restore_db_instance_from_db_snapshot.assert_not_called()
        self.rds.delete_db_instance.assert_not_called()

    def test_shared_db_forged_state_and_foreign_tags_never_delete(self):
        self.ready()
        self.temp["DBInstanceArn"] = ROOT + "db:" + code.SOURCE
        self.assertEqual(self.tick(15), "unverified")
        self.temp["DBInstanceArn"] = ROOT + "db:" + NAME
        self.temp["DbiResourceId"] = "different"
        self.assertEqual(self.tick(20), "unverified")
        self.temp["DbiResourceId"] = "db-123"
        self.rds.list_tags_for_resource.return_value = dict(TagList=[])
        self.assertEqual(self.tick(95, cleanup=True), "unverified")
        self.parameters[code.STATE] = json.dumps(dict(self.state(), arn=ROOT+"db:"+code.SOURCE))
        with self.assertRaises(ValueError):
            self.tick(100)
        self.rds.delete_db_instance.assert_not_called()

    def test_interruption_and_cleanup_retry_never_start_another_instance(self):
        self.tick()
        self.assertEqual(self.tick(20, cleanup=True), "idle")
        self.rds.delete_db_instance.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.tick(95, cleanup=True)
        self.assertEqual(self.state()["phase"], "cleanup")
        self.assertIn("삭제 실패", self.sns.publish.call_args.kwargs["Message"])
        self.rds.delete_db_instance.side_effect = None
        self.tick(100, cleanup=True)
        self.assertEqual(self.rds.delete_db_instance.call_count, 2)
        self.rds.restore_db_instance_from_db_snapshot.assert_called_once()

    def test_unconfirmed_command_times_out_then_cleans_up(self):
        self.ready()
        self.ssm.get_command_invocation.side_effect = LookupError
        self.assertEqual(self.tick(15), "checking")
        self.assertEqual(self.tick(25), "cleanup")
        self.assertFalse(self.state()["passed"])
        self.ssm.send_command.assert_called_once()

    def test_policy_no_shared_db_writes_and_only_one_document(self):
        grants = setup.policy(ACCOUNT, TOPIC, DEV, NET)["Statement"]
        for stmt in grants:
            if ROOT + "db:" + code.SOURCE in stmt["Resource"]:
                self.assertTrue(stmt["Action"].startswith("rds:Describe"))
            if stmt["Action"] == "rds:DeleteDBInstance":
                self.assertEqual(stmt["Resource"], ROOT+"db:erp-dev-restore-20????")
                self.assertIn("aws:ResourceTag/ManagedBy", stmt["Condition"]["StringEquals"])
                self.assertIn("aws:ResourceTag/DrillId", stmt["Condition"]["StringLike"])
            if stmt["Action"] == "ssm:SendCommand":
                self.assertEqual(len(stmt["Resource"]), 2)
                self.assertTrue(stmt["Resource"][0].endswith("/"+DEV))
                self.assertTrue(stmt["Resource"][1].endswith("/ERPDevCheckRestoredDb"))

    def test_plan_does_not_write(self):
        self.source.update(DBParameterGroups=[dict(DBParameterGroupName="pg")], OptionGroupMemberships=[dict(OptionGroupName="og")])
        with tempfile.TemporaryDirectory() as work, patch.object(setup, "discover", return_value=(ACCOUNT, TOPIC, {"erp-dev": DEV})), \
                patch.object(setup, "verify", return_value=(None, None, None, None)), \
                patch.object(setup, "aws", side_effect=[dict(DBInstances=[self.source]), None]) as aws:
            setup.provision(Path(work), False)
            self.assertEqual([c.args[1] for c in aws.call_args_list], ["describe-db-instances", "describe-document"])


if __name__ == "__main__":
    unittest.main()
