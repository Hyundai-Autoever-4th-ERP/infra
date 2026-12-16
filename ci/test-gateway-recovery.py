"""Exercise interruption and retry paths with a local fake Docker engine."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = (Path(__file__).resolve().parents[1] / "deploy/deploy-service.sh").read_text()
DIGEST = "sha256:" + "b" * 64
BASE = "registry/api-gateway@sha256:" + "a" * 64
IMAGE = "registry/api-gateway@" + DIGEST
TOKEN = "b" * 32


class Recovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.write("deploy", SCRIPT.replace("/opt/erp", temp.name))
        self.write("registry.env", "DEV_ECR_REGISTRY=registry\nAWS_REGION=test")
        self.write("live", BASE)
        self.write("deployed.env", "GATEWAY_IMAGE=" + BASE + "\n")
        self.write("accepted", BASE)
        self.write("list-old-images.py", 'import sys; assert sys.argv[1:] == ["registry", "--check-space"]')
        self.write("aws", "exit 0")
        self.write("flock", "exit 0")
        self.write("sync", "exit 0")
        self.write("observe-dev.sh", "exit 0")
        self.write("curl", """echo '{"status":"UP"}'""")
        self.write("check-dev-api.sh", 'test "$1" = api-gateway && test ! -f fail-check')
        self.write("docker", """
case "$1 $2" in
  "compose --env-file")
    case "$*" in
      *"ps -q"*) echo cid ;;
      *"up -d"*)
        if [ "${INTERRUPT:-}" = before ]; then kill -9 "$PPID"; exit 1; fi
        printf '%s' "$GATEWAY_IMAGE" > live
        test "${INTERRUPT:-}" != after || kill -9 "$PPID" ;;
      *) exit 2 ;;
    esac ;;
  "inspect -f") cat live ;;
  "image ls") cat accepted ;;
  "image inspect") for last do :; done; printf '%s\\n' "$last" ;;
  "login --username"|"pull --quiet") exit 0 ;;
  *) exit 2 ;;
esac
""")

    def write(self, name, data):
        path = self.root / name
        path.write_text(("#!/bin/sh\n" if name in
                         ("docker", "curl", "flock", "sync", "aws", "observe-dev.sh", "check-dev-api.sh") else "") + data)
        path.chmod(0o700)

    def call(self, op, token=TOKEN, ok=True, interrupt="", digest=DIGEST):
        proc = subprocess.run(["sh", str(self.root/"deploy"), "api-gateway", digest, op, token],
                              env={**os.environ, "PATH": str(self.root) + ":" + os.environ["PATH"],
                                   "INTERRUPT": interrupt}, capture_output=True, text=True)
        self.assertEqual(proc.returncode == 0, ok, proc.stdout + proc.stderr)
        return proc.stdout

    def state(self):
        return (self.root / ".gateway-release").read_text().split()[3]

    def test_interrupted_before_container_switch(self):
        self.call("deploy", ok=False, interrupt="before")
        self.assertEqual(self.state(), "applying")
        self.call("pending")
        self.assertEqual(self.state(), "restored")
        self.assertEqual((self.root / "live").read_text(), BASE)

    def test_interrupted_after_container_switch(self):
        self.call("deploy", ok=False, interrupt="after")
        self.assertEqual(self.state(), "applying")
        self.assertIn("PENDING " + DIGEST, self.call("pending"))
        self.assertEqual(self.state(), "pending")
        self.assertIn(IMAGE, (self.root / "deployed.env").read_text())

    def test_failed_restore_can_be_rechecked(self):
        self.call("deploy")
        self.write("fail-check", "")
        self.call("rollback", ok=False)
        self.assertEqual(self.state(), "restoring")
        self.assertEqual((self.root / "live").read_text(), BASE)
        self.call("pending", ok=False)
        self.assertEqual(self.state(), "restoring")
        (self.root / "fail-check").unlink()
        self.call("pending")
        self.assertEqual(self.state(), "restored")

    def test_superseded_release_cannot_verify_or_restore(self):
        self.call("deploy")
        digest = "sha256:" + "c" * 64
        token = "c" * 32
        self.call("deploy", token, digest=digest)
        self.call("verify", ok=False)
        self.call("rollback", ok=False)
        self.call("rollback", token, digest=digest)
        self.assertEqual((self.root / "live").read_text(), BASE)


if __name__ == "__main__":
    unittest.main()
