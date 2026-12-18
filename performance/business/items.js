import http from "k6/http";
import { check, sleep } from "k6";
import { Trend } from "k6/metrics";
const base = "https://localhost:18443/api/";
const password = open("./password").trim();
const latency = ["sku", "name", "filter", "deep", "price"].map((n) => new Trend("item_" + n, true));
export const options = {
  hosts: { localhost: "127.0.0.1" },
  setupTimeout: "180s",
  insecureSkipTLSVerify: true,
  scenarios: {
    items: { executor: "per-vu-iterations", vus: 250, iterations: 3, maxDuration: "4m" },
  },
  summaryTrendStats: ["avg", "p(95)", "p(99)", "max"],
  thresholds: { checks: ["rate==1"] },
};
export function setup() {
  const tokens = [];
  for (let i = 1; i <= 250; i++) {
    const res = http.post(
      base + "auth/login",
      JSON.stringify({ employeeNumber: "LT" + String(i).padStart(4, "0"), password }),
      { headers: { "Content-Type": "application/json" } },
    );
    if (res.status !== 200) throw Error("login " + i);
    tokens.push(res.json().data.accessToken);
  }
  return tokens;
}
export default function (tokens) {
  if (__ITER === 0) sleep((__VU % 50) * 0.02);
  const id = __VU,
    n = String(id * 317).padStart(6, "0");
  const headers = { Authorization: "Bearer " + tokens[id - 1], "Content-Type": "application/json" };
  const k = id === 1 ? 4 : (id + __ITER) % 4;
  const path = [
    "?q=BENCH-" + n,
    "?q=" + encodeURIComponent("필터" + n),
    "?category=" + encodeURIComponent("전기") + "&active=true&page=0",
    "?category=" + encodeURIComponent("전기") + "&active=true&page=500",
    "/BENCH-000317",
  ][k];
  const price = 1300 + __ITER;
  const r = http.request(
    k === 4 ? "PATCH" : "GET",
    base + "items" + path,
    k === 4 ? JSON.stringify({ unitPrice: price }) : null,
    { headers, timeout: "45s" },
  );
  latency[k].add(r.timings.duration);
  check(r, {
    "response and content": (res) => {
      if (res.status !== 200) return false;
      const d = res.json().data;
      if (k === 4) return d.unitPrice === price;
      if (k < 2) return d.totalElements === 1 && d.content[0].sku === "BENCH-" + n;
      return (
        d.totalElements === 40000 &&
        d.content.length === 20 &&
        d.content[0].sku === (k === 2 ? "BENCH-000002" : "BENCH-025002") &&
        d.content.every((x) => x.active && x.category === "전기")
      );
    },
  });
  sleep(1);
}
