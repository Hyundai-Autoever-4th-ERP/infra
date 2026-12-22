import http from "k6/http";
import { sleep } from "k6";
import { Counter } from "k6/metrics";
import exec from "k6/execution";

const loop = "http://127.0.0.1:18960";
const base = "https://localhost:18443/api/";
const secret = open("./password").trim();
const quick = __ENV.SMOKE === "1";
const errors = new Counter("business_errors");
export const options = {
  noCookiesReset: true,
  hosts: { localhost: "127.0.0.1" },
  scenarios: {
    office: {
      executor: "ramping-vus",
      stages: quick
        ? [
            { duration: "8s", target: 12 },
            { duration: "55s", target: 12 },
            { duration: "5s", target: 0 },
          ]
        : [
            { duration: "1m", target: 0 },
            { duration: "2m", target: 45 },
            { duration: "3m", target: 145 },
            { duration: "179s", target: 245 },
            { duration: "601s", target: 245 },
            { duration: "2m", target: 0 },
          ],
      startVUs: 0,
      gracefulRampDown: "0s",
      gracefulStop: "0s",
    },
  },
  thresholds: { business_errors: ["count==0"] },
};
let token,
  expiry,
  id,
  count = 0,
  inflight;
const send = (path, obj) =>
  http
    .post(loop + path, JSON.stringify(obj), {
      headers: { "Content-Type": "application/json", "X-Run": __ENV.RUN_KEY },
      timeout: "5s",
    })
    .json();
function api(path, body) {
  const name = path.split("?")[0].replace(/(SO|PO)-\d+-\d+/g, ":no");
  const r = http.request(
    body ? "POST" : "GET",
    base + path,
    body ? JSON.stringify(body) : null,
    {
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: "Bearer " + token } : {}),
      },
      tags: { name },
      redirects: 0,
      timeout: "15s",
    },
  );
  let data = {};
  try {
    data = r.json();
  } catch (_) {}
  const ok = r.status >= 200 && r.status < 300 && data.success;
  errors.add(ok ? 0 : 1);
  send("/event", {
    id,
    path: path.split("?")[0],
    method: body ? "POST" : "GET",
    ms: r.timings.duration,
    status: r.status,
    error: data.error?.code || (!ok ? "unexpected" : null),
    rid: r.headers["X-Request-Id"],
  });
  if (!ok) throw Error("API " + name + " " + r.status);
  return data.data;
}
function auth() {
  const login = !token;
  if (!login && Date.now() < expiry - 60000) return;
  const user = "LT" + String(id).padStart(4, "0");
  const a = api(
    login ? "auth/login" : "auth/refresh",
    login ? { employeeNumber: user, password: secret } : {},
  );
  token = a.accessToken;
  const info = send("/token", { id, token });
  expiry = info.exp * 1000;
  if (
    !expiry ||
    !http.cookieJar().cookiesForURL(base + "auth/refresh").refreshToken
  )
    throw Error("missing session");
}
function day(n) {
  return new Date(Date.now() + 32400000 + n * 86400000)
    .toISOString()
    .slice(0, 10);
}
function order(po) {
  const sku = "LT-" + (101 + (id % 100));
  const line = { sku, quantity: po ? 10 : 1 };
  const result = api(po ? "purchase-orders" : "sales-orders", {
    lines: [line],
    ...(po
      ? {
          vendorCode: "VD-001",
          targetWarehouseCode: "WH-HQ-001",
          expectedArrival: day(3),
        }
      : { requestedDeliveryDate: day(3) }),
  });
  const no = result.poNumber || result.soNumber;
  send("/push", { no, owner: id, step: po ? "confirm" : "approve" });
  return no;
}
function advance(job) {
  const { no, step, owner } = job;
  const root = no.startsWith("PO") ? "purchase-orders" : "sales-orders";
  const list = api(
    root +
      "?keyword=" +
      encodeURIComponent(no) +
      (step === "confirm" ? "&status=DRAFT" : ""),
  );
  if (!list.content.some((x) => (x.poNumber || x.soNumber) === no))
    throw Error("missing " + no);
  const url = root + "/" + no;
  const detail = api(url);
  const body = step === "approve" ? {} : { version: detail.version };
  if (step === "ship") body.shippedDate = day(0);
  if (step === "receive" && root === "sales-orders")
    body.items = detail.lines.map((x) => ({
      sku: x.sku,
      receivedQuantity: x.quantity,
    }));
  const result = api(url + "/" + step, body);
  if (
    result.status !==
    {
      approve: "APPROVED",
      confirm: "CONFIRMED",
      ship: "SHIPPED",
      receive: "RECEIVED",
    }[step]
  )
    throw Error("state " + no);
  send("/push", {
    no,
    owner,
    step: {
      approve: "ship",
      confirm: "receive",
      ship: "receive",
      receive: "done",
    }[step],
  });
}
export default function () {
  // First 12 VUs include each role. The five browser identities are never reused.
  const ids = [1, 11, 12, 51, 52, 53, 54, 55, 56, 57, 58, 59];
  for (let i = 1; i <= 247; i++)
    if (i !== 10 && i !== 50 && !ids.includes(i)) ids.push(i);
  id = ids[__VU - 1];
  try {
    if (!id || send("/alive", { id }).stop) exec.test.abort("guard");
    auth();
    count++;
    const job = send("/take", { id });
    if (job.no) {
      inflight = job.no;
      advance(job);
      inflight = null;
    } else if (id <= 9) {
      api("sales-orders/summary?from=" + day(-7) + "&to=" + day(0));
    } else if (id <= 49) {
      if ((id === 11 || id % 6 === 0) && count % 4 === 1) order(true);
      else api("inventory/items/stocks?sku=LT-" + (101 + (id % 100)));
    } else {
      if (!inflight && ((count + id) % 32 === 0 || (quick && count === 1)))
        inflight = order(false);
      else if (count % 2) api("items");
      else api("sales-orders?size=10");
    }
  } catch (e) {
    errors.add(1);
    send("/event", { id, error: String(e).slice(0, 90), no: inflight });
  }
  sleep(quick ? 1 : 5 + Math.random() * 10);
}
