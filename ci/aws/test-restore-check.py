import json
import runpy
import unittest
from unittest.mock import patch

script = runpy.run_path("monitoring/aws/restore-check.py")
month = "202701"
instance = "erp-dev-restore-" + month
state = dict(month=month, phase="checking", arn="arn:fixture", drill_id="c"*32)
tags = dict(ManagedBy="ERPDevRestoreDrill", DrillMonth=month, DrillId=state["drill_id"])
db = dict(DBInstanceArn=state["arn"], DBInstanceIdentifier=instance, DBInstanceStatus="available",
          PubliclyAccessible=False, StorageEncrypted=True,
          Endpoint=dict(Address=instance + ".fixture.ap-northeast-2.rds.amazonaws.com", Port=5432))


class RestoreTarget(unittest.TestCase):
    def test_only_matching_private_db(self):
        self.assertEqual(script["validate"](month, state, db, tags), db["Endpoint"]["Address"])
        for diff in [dict(DBInstanceIdentifier="erp-trial-shared"), dict(PubliclyAccessible=True),
                     dict(Endpoint=dict(Address="erp-trial-shared.fixture.ap-northeast-2.rds.amazonaws.com")),
                     dict(StorageEncrypted=False),dict(DBInstanceArn="arn:another")]:
            with self.assertRaises(ValueError):
                script["validate"](month, state, dict(db, **diff), tags)
        for diff in (dict(phase="complete"), dict(month="202702"),dict(drill_id="a"*32)):
            with self.assertRaises(ValueError):
                script["validate"](month, dict(state, **diff), db, tags)
        with self.assertRaises(ValueError):
            script["validate"](month, state, db, {})

    def test_ssm_allows_month_only(self):
        with patch.dict(script["install"].__globals__, aws=lambda *a: {"DocumentIdentifiers": []}
                        if a[1]=="list-documents" else self.capture(*a)):
            script["install"]()
        command = self.doc["mainSteps"][0]["inputs"]["runCommand"][0]
        self.assertEqual(command.count("{{"), 1)
        self.assertNotIn("def install", command)
        self.assertEqual(list(self.doc["parameters"]), ["Month"])
        self.assertIn("BEGIN READ ONLY;", command)
        compile(command.split("<<'ERP_PY'")[1].split("\nERP_PY")[0], "<document>", "exec")

    def capture(self, *a):
        self.doc = json.loads(a[-1])


if __name__ == "__main__":
    unittest.main()
