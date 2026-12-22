"""서버에서 서로 호출하는 파일이 모두 같은 위치에 설치되는지 확인한다."""
import subprocess
import tempfile
import unittest
from pathlib import Path


class PackageTest(unittest.TestCase):
    def test_deployment_files(self):
        stage = Path(__file__).resolve().parents[2] / "deploy/stage.sh"
        with tempfile.TemporaryDirectory() as work:
            target = Path(work) / "erp"
            command = ["sh", str(stage), str(target)]
            subprocess.run(command, cwd=work, check=True)
            self.assertEqual({file.name for file in target.iterdir()}, {
                "deploy-service.sh", "blue-green.py", "check-dev-api.sh",
                "slot_check.py", "list-old-images.py", "observe-dev.sh",
            })
            for file in target.iterdir():
                if file.suffix == ".sh":
                    self.assertTrue(file.stat().st_mode & 0o111)
                    subprocess.run(["sh", "-n", str(file)], check=True)
            self.assertNotEqual(
                subprocess.run(command, cwd=work, capture_output=True).returncode, 0
            )


if __name__ == "__main__":
    unittest.main()
