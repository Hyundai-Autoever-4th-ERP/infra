"""Publish a SQL check against the commit that was tested."""
import json
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen

root = "https://api.github.com/repos/Hyundai-Autoever-4th-ERP/" + os.environ["ERP_SERVICE"]
headers = {"Authorization": "Bearer " + os.environ["GH_PASSWORD"], "Content-Type": "application/json"}
with urlopen(Request(root + "/pulls/" + os.environ["PR_NUMBER"], headers=headers), timeout=20) as response:
    pr = json.load(response)
head = os.environ["EXPECTED_SHA"]
base = os.environ["BASE_SHA"]
if pr["state"] != "open" or pr["head"]["sha"] != head or pr["base"]["sha"] != base:
    print("PR updated; a new comparison will run on the next scan")
    raise SystemExit(0)
state = os.environ["SQL_STATE"]
message = {
    "pending": "검사 시작 · Jenkins가 꺼지면 대기, 기동 후 다시 검사",
    "success": "통과",
    "failure": "검증 실패 · Details의 첫 오류 확인",
    "error": "검사 중단(취소 또는 시간 초과) · 다음 스캔에서 재시도",
}[state]
body = {"context": "SQL 재기동 검사", "state": state, "description": f"대상 {base[:8]}와 병합 후 DB 재기동 · {message}", "target_url": os.environ["SQL_BUILD_URL"]}
try:
    with urlopen(Request(root + "/statuses/" + head, data=json.dumps(body).encode(), headers=headers), timeout=20) as response:
        print("GitHub commit status:", response.status, state)
except HTTPError as exc:
    if exc.code == 403:
        print("GitHub App needs Commit statuses: write; keeping the Jenkins result")
        raise SystemExit(3)
    raise
