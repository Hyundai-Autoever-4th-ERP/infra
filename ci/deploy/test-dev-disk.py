"""Exercise disk limits and image retention without touching a Docker daemon."""
import datetime
import fcntl
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
SPEC = importlib.util.spec_from_file_location("disk", DEPLOY / "images/list-old-images.py")
disk = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(disk)
REGISTRY = "123456789012.dkr.ecr.ap-northeast-2.amazonaws.com"
REPO = REGISTRY + "/erp-item"


class DiskTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        Path(".env").touch()
        Path("deployed.env").touch()
        Path("blue-green").mkdir()
        Path("blue-green/enabled").touch()
        Path("blue-green/slots.env").touch()
        self.images = []
        self.containers = {}
        self.removed = []
        self.image(tag="erp-rollback/erp-item:accepted")
        self.image(tag="erp-rollback/erp-item:previous")
        mock = patch.object(disk, "docker", side_effect=self.docker)
        mock.start()
        self.addCleanup(mock.stop)

    def image(self, repo=REPO, tag=None, days=8):
        ident = f"sha256:{len(self.images) + 1:064x}"
        digest = f"{repo}@sha256:{len(self.images) + 100:064x}"
        created = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)
        self.images.append({"Id": ident, "Created": created.isoformat(),
                            "RepoDigests": [digest], "RepoTags": [tag] if tag else None})
        return ident, digest

    def docker(self, *args):
        if args[:2] == ("image", "ls"):
            return "\n".join(i["Id"] for i in self.images)
        if args[:2] == ("image", "inspect"):
            return json.dumps(self.images)
        if args == ("ps", "-aq", "--no-trunc"):
            return "\n".join(self.containers)
        if args[:4] == ("container", "inspect", "-f", "{{.Image}}"):
            return "\n".join(self.containers[name] for name in args[4:])
        if args == ("info", "--format", "{{.DockerRootDir}}"):
            return "/separate/docker"
        if args[:3] == ("image", "rm", "--no-prune") and len(args) == 4:
            self.removed.append(args[3])
            return ""
        self.fail(args)

    def clean(self, apply=True):
        out = io.StringIO()
        with redirect_stdout(out):
            disk.clean(REGISTRY, apply)
        return out.getvalue()

    def test_only_old_unpinned_images_in_the_exact_erp_repository(self):
        self.containers = {"running": self.image()[0], "stopped": self.image()[0]}
        self.image(days=6)
        self.image(repo=REGISTRY + "/erp-sales")  # no rollback pins
        self.image(repo=REGISTRY + "/other")
        self.image(repo="other.example/erp-item")
        self.image(tag="erp-rollback/erp-item:emergency")
        self.image(tag=REGISTRY + "/other:latest")
        self.image(tag="redis:latest")
        self.image()
        self.images[-1]["RepoDigests"] = None
        self.image()
        self.images[-1]["RepoDigests"].append("other.example/erp-item@sha256:" + "f" * 64)
        Path(".env").write_text(f'ITEM_IMAGE="{self.image()[1]}" # fallback\n')
        Path("deployed.env").write_text(f"ITEM_IMAGE={self.image()[1]}\n")
        Path("blue-green/slots.env").write_text(
            f"BG_ITEM_BLUE={self.image()[1]}\nBG_ITEM_GREEN={self.image()[1]}\n")
        Path(".gateway-release").write_text(
            f"token {self.image()[1]} {self.image()[1]} restored {self.image()[0]}\n")
        old = self.image()[0]
        self.assertIn(old, self.clean(apply=False))
        self.assertFalse(self.removed)
        self.clean()
        self.assertEqual(self.removed, [old])

    def test_locked_or_unfinished_deployment_always_skips(self):
        self.image()
        with open(".deploy.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("Skipping", self.clean())
        journal = Path("blue-green/transition.json")
        journal.write_text("{}")
        self.assertIn("Skipping", self.clean())
        journal.unlink()
        for state in ("pending", "restoring", "applying", "invalid"):
            Path(".gateway-release").write_text(f"token a b {state}")
            self.assertIn("Skipping", self.clean())
        self.assertFalse(self.removed)

    def test_missing_slot_config_fails_closed(self):
        self.image()
        Path("blue-green/slots.env").unlink()
        with self.assertRaises(FileNotFoundError):
            self.clean()
        self.assertFalse(self.removed)

    def test_preflight_checks_docker_filesystem_and_inodes(self):
        stats = SimpleNamespace(f_bavail=1536, f_frsize=1024 * 1024, f_favail=10000)
        with patch.object(os, "statvfs", return_value=stats) as stat, redirect_stdout(io.StringIO()):
            disk.check_space()
            stat.assert_called_once_with("/separate/docker")
            for stats.f_bavail, stats.f_favail in ((1535, 10000), (2048, 9999)):
                with self.assertRaisesRegex(SystemExit, "Insufficient space"):
                    disk.check_space()

    def test_full_disk_stops_before_redis_and_ecr_pulls(self):
        script = (DEPLOY / "deploy-service.sh").read_text()
        Path("deploy").write_text(script.replace("/opt/erp", os.getcwd()))
        Path("registry.env").write_text("DEV_ECR_REGISTRY=registry\nAWS_REGION=test\n")
        Path("list-old-images.py").write_text("import sys\nsys.exit('low disk')\n")
        for cmd, body in {"docker": "touch called", "aws": "touch called", "flock": "exit 0",
                          "observe-dev.sh": "exit 0"}.items():
            Path(cmd).write_text("#!/bin/sh\n" + body + "\n")
            Path(cmd).chmod(0o700)
        for service in ("erp-auth", "api-gateway", "erp-item"):
            proc = subprocess.run(["sh", "deploy", service, "sha256:" + "f" * 64],
                                  env={**os.environ, "PATH": os.getcwd() + ":" + os.environ["PATH"]},
                                  capture_output=True, text=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("low disk", proc.stderr)
            self.assertFalse(Path("called").exists())


if __name__ == "__main__":
    unittest.main()
