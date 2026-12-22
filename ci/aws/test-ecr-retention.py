"""Synthetic ECR metadata and local host pins. No AWS access, Docker socket or credentials."""
from datetime import datetime, timezone
import fcntl
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[2] / "deploy/images/ecr-retention.py"
SPEC = importlib.util.spec_from_file_location("retention", SCRIPT)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)
NOW = 1797380000
ACCOUNT = "123456789012"
REGISTRY = ACCOUNT + ".dkr.ecr.ap-northeast-2.amazonaws.com"
REPO = "erp-item"
PREFIX = REGISTRY + "/" + REPO + "@"
INDEX = "application/vnd.oci.image.index.v1+json"


def digest(n):
    return f"sha256:{n:064x}"


def image(n, **overrides):
    data = dict(repositoryName=REPO, registryId=ACCOUNT, imageDigest=digest(n),
                imageManifestMediaType="application/vnd.oci.image.manifest.v1+json",
                artifactMediaType="application/vnd.oci.image.config.v1+json", imagePushedAt=NOW-90*86400)
    data.update(overrides)
    return data


class RetentionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.write(".deploy.lock")
        self.write("blue-green/enabled")
        self.write("registry.env", "DEV_ECR_REGISTRY=" + REGISTRY)
        self.write("deployed.env", "ITEM_IMAGE=" + PREFIX + digest(1))
        self.write("blue-green/slots.env", f"BG_ITEM_BLUE={PREFIX}{digest(1)}\nBG_ITEM_GREEN={PREFIX}{digest(2)}")
        self.write(".env", f"SECRET=NOT_FOR_EXPORT\nITEM_IMAGE={PREFIX}{digest(4)}")
        self.write(".before-blue-green.abc/deployed.env", f"ITEM_IMAGE={PREFIX}{digest(5)}")
        self.images = [(1, "accepted"), (3, "previous"), (6, None)]
        self.rows = [image(n) for n in range(1, 8)]
        self.indexes = []
        for mock in (patch.object(tool, "run", side_effect=self.run_command),
                     patch.object(tool.time, "time", return_value=NOW)):
            mock.start()
            self.addCleanup(mock.stop)

    def write(self, name, data=""):
        path = self.root/name
        path.parent.mkdir(exist_ok=True)
        path.write_text(data)

    def run_command(self, *cmd):
        if cmd[:3] == ("docker", "image", "ls"):
            return "\n".join(digest(n+100) for n, _ in self.images)
        if cmd[:3] == ("docker", "image", "inspect"):
            lines = []
            for n, label in self.images:
                tags = [f"erp-rollback/{REPO}:" + label] if label else []
                lines.append(f"{digest(n+100)} {json.dumps(tags)} {json.dumps([PREFIX + digest(n)])}")
            return "\n".join(lines)
        if cmd[:3] == ("aws", "sts", "get-caller-identity"):
            return json.dumps(dict(Account=ACCOUNT))
        if cmd[:3] in (("aws", "ecr", "describe-images"), ("aws", "ecr", "batch-get-image")):
            self.assertEqual(cmd[cmd.index("--registry-id")+1], ACCOUNT)
            self.assertEqual(cmd[cmd.index("--repository-name")+1], REPO)
            self.assertEqual(cmd[cmd.index("--region")+1], "ap-northeast-2")
            return json.dumps(dict(imageDetails=self.rows, images=self.indexes))
        self.fail(cmd)

    def report(self):
        snapshot = tool.export_pins(self.root)
        self.assertNotIn("NOT_FOR_EXPORT", json.dumps(snapshot))
        return tool.preview(snapshot, [REPO])["repositories"][REPO]

    def test_protect_both_slots_both_rollbacks_cached_and_bootstrap_images(self):
        self.assertEqual(self.report()["candidates"], [digest(7)])
        self.assertEqual(set(tool.export_pins(self.root)["repositories"]), set(tool.SERVICES))
        self.images.pop(1)
        self.assertIn("blocked", self.report())

    def test_keep_all_tags_recent_push_pull_restore_and_non_runnable_artifacts(self):
        sha = "a"*40 + "-13"
        recent = datetime.fromtimestamp(NOW-30*86400, timezone.utc).isoformat()
        self.rows.extend([
            image(8, imageTags=[sha, "manual-"+sha, "legacy"]),
            image(9, imagePushedAt=recent), image(10, lastRecordedPullTime=recent),
            image(11, lastActivatedAt=recent), image(12, imageStatus="ARCHIVED"),
            image(13, artifactMediaType="application/vnd.unknown"),
            image(14), image(15, subjectManifestDigest=digest(14)),
            image(16, lastRecordedPullTime=NOW-31*86400),
        ])
        report = self.report()
        self.assertEqual(report["tags"], {"auto":1, "manual":1, "other":1})
        self.assertEqual(report["candidates"], [digest(7), digest(16)])

    def test_retain_untagged_children_of_multi_platform_builds(self):
        self.rows.append(image(8, imageTags=["multi"], imageManifestMediaType=INDEX))
        with self.assertRaisesRegex(ValueError, "Incomplete index"):
            self.report()
        manifest = dict(mediaType=INDEX, manifests=[dict(digest=digest(7))])
        self.indexes.append(dict(imageId=dict(imageDigest=digest(8)), imageManifest=json.dumps(manifest)))
        self.assertFalse(self.report()["candidates"])

    def test_pending_or_locked_deployment_cannot_supply_pins(self):
        with (self.root/".deploy.lock").open() as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.report()
        for state in ("", "token a b pending"):
            self.write(".gateway-release", state)
            with self.assertRaises(ValueError):
                self.report()
        self.write(".gateway-release", "token a b verified")
        self.write("blue-green/transition.json", "{}")
        with self.assertRaises(ValueError):
            self.report()

    def test_missing_or_untrusted_state_is_not_a_preview_candidate(self):
        self.assertIn("blocked", tool.preview(None, [REPO])["repositories"][REPO])
        snapshot = tool.export_pins(self.root)
        for invalid in ({"registry":"elsewhere"}, {"observedAt":NOW-901}, {"observedAt":NOW+1}):
            with self.assertRaises(ValueError):
                tool.preview({**snapshot, **invalid}, [REPO])
        self.rows.pop(0)
        self.assertIn("blocked", self.report())
        self.write("deployed.env", "ITEM_IMAGE=" + PREFIX + digest(7))
        self.assertIn("blocked", self.report())

    def test_read_only_allowlist_and_incomplete_aws_response(self):
        for op, repo in (("batch-delete-image", REPO), ("describe-images","erp-frontend")):
            with self.assertRaises(ValueError):
                tool.ecr(op, ACCOUNT, repo)
        self.rows.append(image(20, registryId="000000000000"))
        with self.assertRaises(ValueError):
            self.report()
        with patch.object(tool, "run", return_value='{"NextToken":"partial"}'):
            with self.assertRaises(ValueError):
                tool.ecr("describe-images", ACCOUNT, REPO)


if __name__ == "__main__":
    unittest.main()
