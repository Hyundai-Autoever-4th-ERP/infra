"""List same-repository pull requests that change startup SQL."""
import json
import os
from urllib.request import Request, urlopen

org = "Hyundai-Autoever-4th-ERP"
token = os.environ["GH_PASSWORD"]


def pages(path):
    url = f"https://api.github.com/repos/{org}/{path}?per_page=100"
    while url:
        with urlopen(Request(url, headers={"Authorization": f"Bearer {token}"}), timeout=20) as response:
            yield from json.load(response)
            links = response.headers.get("Link", "").split(",")
            url = next((link.split(">")[0].strip(" <") for link in links if 'rel="next"' in link), None)


for domain in ("auth", "item", "inventory", "notification", "procurement", "sales"):
    repo = f"erp-{domain}"
    for pr in pages(f"{repo}/pulls"):
        head = pr["head"]
        if (head["repo"] or {}).get("full_name") != f"{org}/{repo}":
            continue
        files = pages(f"{repo}/pulls/{pr['number']}/files")
        if any(path.startswith("src/main/resources/") and path.endswith(".sql")
               for file in files for path in (file["filename"], file.get("previous_filename", ""))):
            print(repo, pr["number"], head["sha"], pr["base"]["sha"])
