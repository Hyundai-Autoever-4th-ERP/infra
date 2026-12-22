"""Test the package transferred to the load generator without contacting AWS."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PREPARE = Path(__file__).resolve().parents[1] / "aws/prepare.py"
APP = "10.83.0.12"
DB = "erp250-lab-test.example.ap-northeast-2.rds.amazonaws.com"


class ClientPackage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.client = root / "client"
        self.client.mkdir()
        (self.client / "pw").write_text("fixture")
        config = {
            "services": {"db": {}, "web": {}, "gateway": {"environment": {}}},
            "volumes": {"pg": {}},
        }
        (root / "compose.json").write_text(json.dumps(config))
        (root / "init.sql").write_text("CREATE DATABASE sales_db OWNER sales_app;")

    def prepare(self, host=APP, database=DB):
        return subprocess.run(
            [sys.executable, str(PREPARE), host, database],
            cwd=self.client,
            text=True,
            capture_output=True,
        )

    def test_flat_client_package(self):
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        scripts = {
            p.name: p.read_text()
            for p in self.client.iterdir()
            if p.suffix in (".py", ".js")
        }
        self.assertEqual(
            set(scripts),
            {
                "run.py",
                "races.py",
                "number_race.py",
                "business.js",
                "search.js",
                "collect.py",
                "report.py",
            },
        )
        for name in ("races.py", "collect.py", "run.py"):
            self.assertIn(f'"psql", "-h", "{DB}"', scripts[name])
        for name in ("races.py", "run.py", "business.js", "search.js"):
            self.assertIn(APP + ":18443", scripts[name])
            self.assertNotIn("localhost:18443", scripts[name])

    def test_non_lab_target_leaves_no_package(self):
        for ip, host in (("127.0.0.1", DB), (APP, "db.example.com")):
            with self.subTest(ip=ip, host=host):
                result = self.prepare(ip, host)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("AppPrivate", result.stderr)
                self.assertEqual([p.name for p in self.client.iterdir()], ["pw"])
