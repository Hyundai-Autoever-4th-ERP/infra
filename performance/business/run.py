"""Loopback coordinator. Run inside the staging directory with the browser build and k6."""

import asyncio as a
import base64
import json
import os
import random
import re
import secrets
import shutil
import ssl
import sys
import time
from collections import defaultdict, deque
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, TCPConnector, web
from playwright.async_api import async_playwright

quick = "--smoke" in sys.argv
host = "https://localhost:18443"
key = secrets.token_hex(24)
out = Path("run-" + str(int(time.time())))
out.mkdir(mode=0o700)
events = (out / "events.jsonl").open("w", buffering=1)
queues = defaultdict(deque)
tokens = {}
last = {}
listeners = {}
connected = set()
halt = a.Event()
start = time.time()


def log(**kw):
    print(json.dumps(dict(at=round(time.time(), 3), **kw)), file=events)


def remember(i, token):
    part = token.split(".")[1]
    data = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    exp = data["exp"]
    if i not in listeners:
        listeners[i] = a.create_task(stream(i))
    tokens[i] = (token, exp)
    last[i] = time.time()
    log(kind="session", id=i, exp=exp, ttl=exp - data["iat"])
    return exp


async def stream(i):
    while time.time() - last[i] < 35 and not halt.is_set():
        try:
            headers = {"Authorization": "Bearer " + tokens[i][0]}
            async with client.get(
                host + "/api/notifications/stream",
                headers=headers,
                allow_redirects=False,
            ) as res:
                if res.status != 200:
                    log(kind="stream_error", id=i, status=res.status)
                    if res.status == 401:
                        tokens[i] = ("", 0)
                    await a.sleep(1)
                    continue
                connected.add(i)
                async for raw in res.content:
                    if not raw.startswith(b"event:"):
                        continue
                    event = raw.split(b":", 1)[1].strip().decode()
                    if event not in ("ready", "changed"):
                        continue
                    t = time.monotonic()
                    async with client.get(
                        host + "/api/notifications",
                        headers={"Authorization": "Bearer " + tokens[i][0]},
                        allow_redirects=False,
                    ) as r:
                        await r.read()
                        log(
                            kind=event,
                            id=i,
                            status=r.status,
                            ms=(time.monotonic() - t) * 1000,
                            rid=r.headers.get("X-Request-Id"),
                        )
        except Exception as e:
            log(kind="stream_error", id=i, error=type(e).__name__)
            await a.sleep(1)
        finally:
            connected.discard(i)


async def handle(r):
    if r.headers.get("X-Run") != key:
        raise web.HTTPForbidden()
    x = await r.json()
    i = x.get("id")
    result = {}
    if r.path == "/alive":
        last[i] = time.time()
        result = {"stop": halt.is_set()}
    elif r.path == "/token":
        result = {"exp": remember(i, x["token"])}
    elif r.path == "/event":
        log(kind="api", **x)
        if x.get("status") == 401:
            tokens[i] = ("", 0)
    elif r.path == "/take":
        q = queues["manager" if i < 10 else "staff" if i < 50 else i]
        if q:
            result = q.popleft()
    elif r.path == "/push":
        log(kind="handoff", **x)
        if x["step"] != "done":
            target = (
                "manager"
                if x["step"] in ("approve", "confirm")
                else x["owner"]
                if x["step"] == "receive" and x["no"].startswith("SO")
                else "staff"
            )
            queues[target].append(x)
    return web.json_response(result)


async def screen(browser, i):
    ctx = await browser.new_context(ignore_https_errors=True, timezone_id="Asia/Seoul")
    page = await ctx.new_page()
    page.set_default_timeout(12000)
    await page.route(
        "**/*",
        lambda route: (
            route.continue_()
            if route.request.url.startswith(host + "/")
            else route.abort()
        ),
    )
    await page.goto(host + "/login")
    await page.locator("input").nth(0).fill(f"LT{i:04}")
    await page.locator("input").nth(1).fill(Path("password").read_text())
    await page.locator("input").nth(1).press("Enter")
    await page.wait_for_function(
        "()=>!!JSON.parse(sessionStorage.getItem('erp-session'))?.state?.accessToken"
    )
    remember(
        i,
        await page.evaluate(
            "JSON.parse(sessionStorage.getItem('erp-session')).state.accessToken"
        ),
    )
    n = 0
    while not halt.is_set():
        last[i] = time.time()
        if tokens[i][1] < time.time() + 60:
            res = await ctx.request.post(host + "/api/auth/refresh", data={})
            token = (await res.json())["data"]["accessToken"]
            await page.evaluate(
                """t=>{let s=JSON.parse(sessionStorage.getItem('erp-session'));s.state.accessToken=t;sessionStorage.setItem('erp-session',JSON.stringify(s))}""",
                token,
            )
            remember(i, token)
        path = "sales-orders" if (i + n) % 2 == 0 else "items"
        t = time.monotonic()
        try:
            async with page.expect_response(
                lambda r: (
                    "/api/" in r.url
                    and ("sales-orders/summary" if path == "sales-orders" else "/items")
                    in r.url
                )
            ) as future:
                await page.goto(host + "/" + path, wait_until="domcontentloaded")
            res = await future.value
            assert res.ok
            await (
                page.locator("tbody tr td")
                .filter(
                    has_text=re.compile(
                        r"SO-\d+|[A-Z]+-\w+" if path == "sales-orders" else r"\S+"
                    )
                )
                .first.wait_for()
            )
            if path == "sales-orders":
                await (
                    page.locator("button .font-kpi")
                    .filter(has_text=re.compile("[0-9]"))
                    .first.wait_for()
                )
            await page.evaluate(
                "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))"
            )
            first = await page.locator("tbody tr").first.inner_text()
            elapsed = (time.monotonic() - t) * 1000
            timing = res.request.timing
            # Navigation and resource timings use the same browser clock. Never persist URLs.
            navigation = await page.evaluate("""() => ({
                origin: performance.timeOrigin,
                domMs: performance.getEntriesByType('navigation')[0].domContentLoadedEventEnd,
                assets: performance.getEntriesByType('resource')
                    .filter(r => ['script', 'link', 'css'].includes(r.initiatorType))
                    .reduce((n, r) => n + r.transferSize, 0)
            })""")
            log(
                kind="screen",
                first=n == 0,
                requestOffsetMs=timing["startTime"] - navigation["origin"],
                responseEndMs=timing["responseEnd"],
                domMs=navigation["domMs"],
                assetBytes=navigation["assets"],
                id=i,
                path=path,
                order=(re.findall(r"SO-\d+-\d+", first) or [None])[0],
                ms=elapsed,
                rid=res.headers.get("x-request-id"),
            )
        except Exception as e:
            log(kind="screen_fail", id=i, path=path, error=type(e).__name__)
        n += 1
        await a.sleep(random.uniform(5, 15))


async def watch():
    while not halt.is_set():
        now = time.time()
        valid = [
            i for i, (_, exp) in tokens.items() if exp > now and now - last[i] < 35
        ]
        log(
            kind="sample",
            valid=len(valid),
            hq=sum(i <= 50 for i in valid),
            sse=len(connected),
            queue=sum(map(len, queues.values())),
        )
        await a.sleep(1)


async def guard():
    while not halt.is_set():
        for db, sql in [
            (
                "inventory",
                """SELECT EXISTS(SELECT FROM stocks WHERE current_stock<reserved_stock OR reserved_stock<0)
 OR EXISTS(SELECT FROM stock_movements GROUP BY reference_no,sku,warehouse_code,movement_type HAVING count(*)>1)""",
            ),
            (
                "notification",
                "SELECT EXISTS(SELECT FROM notifications WHERE recipient_employee_number !~ '^LT[0-9]{4}$')",
            ),
        ]:
            p = await a.create_subprocess_exec(
                "docker",
                "exec",
                "erp250-db-1",
                "psql",
                "-U",
                "postgres",
                db + "_db",
                "-Atc",
                sql,
                stdout=-1,
            )
            if (await p.communicate())[0].strip() != b"f":
                log(kind="halt", database=db)
                halt.set()
                return
        await a.sleep(3)


async def main():
    global client
    app = web.Application()
    app.router.add_post("/{path}", handle)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 18960).start()
    sslctx = ssl.create_default_context(cafile="cert/server.pem")
    exe = shutil.which("k6") or str(next(Path.cwd().glob("k6-*/k6")))
    async with (
        ClientSession(
            connector=TCPConnector(limit=650, ssl=sslctx),
            timeout=ClientTimeout(total=None, sock_connect=5, sock_read=40),
        ) as client,
        async_playwright() as pw,
    ):
        browser = await pw.chromium.launch(
            executable_path=os.environ.get(
                "CHROME_BIN",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            )
        )
        checks = [a.create_task(screen(browser, i)) for i in [10, 50, 248, 249, 250]]
        checks.extend([a.create_task(watch()), a.create_task(guard())])
        for _ in range(40):
            if len(connected) == 5:
                break
            await a.sleep(0.5)
            for task in checks:
                if task.done():
                    task.result()
        assert len(connected) == 5, "browser login/SSE precheck failed"
        log(kind="begin")
        env = dict(
            os.environ,
            RUN_KEY=key,
            SMOKE=str(int(quick)),
            SSL_CERT_FILE=str(Path("cert/server.pem").resolve()),
            K6_NO_USAGE_REPORT="true",
        )
        with (out / "k6.log").open("w") as output:
            proc = await a.create_subprocess_exec(
                exe,
                "run",
                "--insecure-skip-tls-verify",
                "--quiet",
                "--summary-export=" + str(out / "summary.json"),
                "business.js",
                env=env,
                stdout=output,
                stderr=-2,
            )
            while proc.returncode is None:
                if halt.is_set() or any(task.done() for task in checks):
                    proc.terminate()
                    break
                await a.sleep(1)
            code = await proc.wait()
        halt.set()
        for task in checks + list(listeners.values()):
            task.cancel()
        await a.gather(*checks, *listeners.values(), return_exceptions=True)
        await browser.close()
        await runner.cleanup()
        log(kind="end", code=code)
        print(out, code)
        if code:
            raise SystemExit(code)


if __name__ == "__main__":
    a.run(main())
