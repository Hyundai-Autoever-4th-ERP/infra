"""Run the item candidate probe with local HTTP and Docker command fixtures."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

PROBE = Path(__file__).resolve().parents[1] / "deploy/check-dev-api.sh"


class CandidateTest(unittest.TestCase):
    def exercise(self, fail=""):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            probe = root / "check.sh"
            probe.write_text(PROBE.read_text().replace("/opt/erp/smoke-headers", work))
            (root / "auth-login.json").write_text('{"employeeNumber":"fixture"}')
            curl = root / "curl"
            curl.write_text("""#!/bin/sh
while [ "$1" != -o ]; do shift; done
echo '{"accessToken":"test","employeeNumber":"fixture"}' > "$2"
echo 200
""")
            docker = root / "docker"
            docker.write_text('''#!/usr/bin/env python3
import sys, os, json
from urllib.parse import parse_qs, urlparse
url = sys.argv[-1]
assert "Authorization: Bearer test" in sys.stdin.read()
with open("calls","a") as log:
    print(url, file=log)
size = int(parse_qs(urlparse(url).query)["size"][0])
row = dict(id=1, sku="S", name="part", active=True)
fail = os.environ["FAIL"] == str(size)
data = dict(page=0, size=size, totalElements=21, totalPages=0 if fail else (21+size-1)//size, content=[row]*size)
print(json.dumps(dict(success=True, data=data, error=None)))
print(200, end="")
''')
            for cmd in (curl, docker):
                cmd.chmod(0o700)
            result = subprocess.run(["sh", str(probe), "erp-item", "item-peer", "item-green", "router", "router"],
                                    env={**os.environ, "PATH": work + ":" + os.environ["PATH"], "FAIL": fail},
                                    cwd=work, capture_output=True, text=True)
            return result, (root / "calls").read_text().splitlines()

    def test_candidate_only(self):
        result, calls = self.exercise()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["http://item-green:8082/api/v1/items?size=1",
                                 "http://item-green:8082/api/v1/items?page=0&size=20"])

    def test_bad_metadata_stops_switch(self):
        for size, count in [("1", 1), ("20", 2)]:
            result, calls = self.exercise(size)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(len(calls), count)


if __name__ == "__main__":
    unittest.main()
