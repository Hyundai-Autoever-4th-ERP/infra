"""Jenkins filesystem and Parameter Store contract tests without host or AWS access."""
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "monitoring/collectors/jenkins-metrics.py"
SPEC = importlib.util.spec_from_file_location("collector", SCRIPT)
collector = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(collector)
XML = """<flow-build>
<actions><result>UNSTABLE</result><secret>NOT_FOR_EXPORT</secret></actions>
<timestamp>1797000000000</timestamp><startTime>1797000002123</startTime>
<result>SUCCESS</result><duration>2123</duration><completed>true</completed>
</flow-build>"""


class JenkinsMetricsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.jobs = self.home / "jobs"

    def build(self, path, number, data=XML):
        file = self.jobs / path / "builds" / str(number) / "build.xml"
        file.parent.mkdir(parents=True)
        file.write_text(data)
        return file

    def collect(self):
        disk = SimpleNamespace(f_blocks=1000, f_bfree=400, f_bavail=300)
        with patch.object(collector.os, "statvfs", return_value=disk), \
                patch.object(Path, "read_text", return_value="MemAvailable: 2048123 kB\n"), \
                patch.object(collector.time, "time", return_value=1797000300):
            return collector.collect(self.home)

    def test_main_and_classic_jobs_only_latest_finished_numeric_build(self):
        self.build("other", 8)
        self.build("erp-notification/branches/develop", 21)
        self.build("erp-item", 103, XML.replace("1797000002123", "1797000001000"))
        self.build("erp-item/branches/main", 9)
        self.build("erp-item/branches/main", 10, XML.replace("SUCCESS", "FAILURE"))
        self.build("erp-item/branches/main", 11, XML.replace("true", "false"))
        self.build("erp-item/branches/main", 12, "<flow-build>")
        self.build("erp-dev-release", 1, XML.replace("<startTime>1797000002123</startTime>", ""))
        self.assertEqual(self.collect(), dict(
            at=1797000300, disk_used_pct=66.67, mem_avail_mib=2000, jobs={
                "erp-item": dict(number=10, ts=1797000002, duration_s=2.123, success=0),
                "erp-dev-release": dict(number=1, ts=1797000000, duration_s=2.123, success=1)}))

    def test_reject_symlinks_entities_oversize_xml_and_invalid_numeric_values(self):
        file = self.build("foreign", 3)
        (self.jobs / "erp-inventory").symlink_to(file.parents[2])
        fake = self.build("erp-sales", 1)
        fake.unlink()
        fake.symlink_to(file)
        self.build("erp-item", 1, '<!DOCTYPE flow-build [<!ENTITY a "0">]>' + XML)
        self.build("erp-item", 2, XML.replace(">2123<", ">NOT_FOR_EXPORT<"))
        self.build("erp-item", 3, XML + " " * collector.MAX_XML)
        self.assertEqual(self.collect()["jobs"], {})

    def test_one_compact_parameter_without_free_text(self):
        for job in collector.JOBS:
            self.build(job, 42)
        with patch.object(collector.subprocess, "run") as command:
            collector.publish(self.collect())
            command.assert_called_once()
            args = command.call_args.args[0]
            self.assertEqual(args[:7], ["aws", "ssm", "put-parameter", "--name",
                                       "/erp/monitoring/jenkins", "--type", "String"])
            self.assertEqual(args[-3:], ["--overwrite", "--region", "ap-northeast-2"])
            value = args[args.index("--value") + 1]
            self.assertLess(len(value.encode()), 4096)
            self.assertNotIn("NOT_FOR_EXPORT", value)
            self.assertEqual(set(json.loads(value)["jobs"]), set(collector.JOBS))

    def test_ambiguous_or_missing_mount_is_rejected(self):
        with patch.object(collector.subprocess, "check_output", return_value="/srv/jenkins\n") as docker:
            self.assertEqual(collector.jenkins_home(), "/srv/jenkins")
            args = docker.call_args.args[0]
            self.assertIn("/var/jenkins_home", args[-2])
            self.assertEqual(args[-1], "jenkins")
            for docker.return_value in ("", "/", "/one\n/two", "relative"):
                with self.assertRaises(ValueError):
                    collector.jenkins_home()


if __name__ == "__main__":
    unittest.main()
