"""Capture a local Grafana view for a fixed run without exporting credentials."""

import asyncio
import json
import os
import sys
from pathlib import Path
import requests
from playwright.async_api import async_playwright

base = "http://127.0.0.1:18301"
password = Path("metrics/grafana.key").read_text().strip()


async def capture(start, end, target, dashboard):
    if dashboard not in ("api", "delivery"):
        raise ValueError("Select api or delivery")
    board = json.loads(
        (
            Path(__file__).resolve().parents[3]
            / f"monitoring/dashboards/{dashboard}.json"
        )
        .read_text()
        .replace('"erp-prom"', '"erp-prometheus"')
    )
    client = requests.Session()
    client.auth = ("admin", password)
    r = client.post(
        base + "/api/dashboards/db",
        json={"dashboard": board, "overwrite": True},
        timeout=10,
    )
    r.raise_for_status()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            executable_path=os.environ.get(
                "CHROME_BIN",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            )
        )
        ctx = await browser.new_context(viewport={"width": 1480, "height": 1120})
        auth = await ctx.request.post(
            base + "/login", data=dict(user="admin", password=password)
        )
        assert auth.ok
        page = await ctx.new_page()
        await page.goto(
            base + r.json()["url"] + f"?from={start}&to={end}&kiosk&theme=light"
        )
        await page.wait_for_selector("canvas", timeout=25000)
        await page.wait_for_timeout(3000)
        print((await page.locator("body").inner_text())[:240])
        await page.screenshot(path=target)
        await browser.close()


if __name__ == "__main__":
    asyncio.run(
        capture(
            int(sys.argv[1]),
            int(sys.argv[2]),
            sys.argv[3],
            sys.argv[4] if len(sys.argv) > 4 else "api",
        )
    )
