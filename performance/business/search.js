// Run separately after the mixed workload, using only the sandbox accounts.
import http from "k6/http";
import { check, sleep } from "k6";
import { Trend } from "k6/metrics";

const base = "https://localhost:18443/api/";
const password = open("./password").trim();
const cases = [
  ["LT-101", "LT-101", new Trend("search_sku", true)],
  ["검증부품200", "LT-200", new Trend("search_name", true)],
  ["LT-NOTFOUND", null, new Trend("search_empty", true)],
];
export const options = {
  scenarios: { search: { executor: "per-vu-iterations", vus: 20, iterations: 15 } },
  thresholds: { checks: ["rate==1"] },
  summaryTrendStats: ["avg", "p(95)", "p(99)"],
};
let token;
export default function () {
  if (!token) {
    const employeeNumber = "LT" + String(50 + __VU).padStart(4, "0");
    const login = http.post(base + "auth/login", JSON.stringify({ employeeNumber, password }), {
      headers: { "Content-Type": "application/json" },
    });
    if (!check(login, { login: r => r.status === 200 && !!r.json("data.accessToken") })) return;
    token = login.json("data.accessToken");
  }
  const [q, sku, latency] = cases[(__VU + __ITER) % cases.length];
  const response = http.get(base + "items?q=" + encodeURIComponent(q), {
    headers: { Authorization: "Bearer " + token },
  });
  latency.add(response.timings.duration);
  check(response, {
    "matching items only": r => {
      if (r.status !== 200) return false;
      const page = r.json("data");
      return page.totalElements === (sku ? 1 : 0) && page.content.length === page.totalElements
        && (!sku || page.content[0].sku === sku);
    },
  });
  sleep(0.3);
}
