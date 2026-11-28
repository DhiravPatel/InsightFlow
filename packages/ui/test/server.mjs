// Loopback test server for the Playwright suite: serves the built bundles and test pages, and
// fakes the *host* endpoint (/insights/*) with the real contract fixtures exported from the
// Python package (packages/sdk-ts/contract/fixtures). Pages are sent with a strict CSP:
// no 'unsafe-eval' and connect-src 'self', so any CDN or eval use would fail in the browser.
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const FIX = fileURLToPath(new URL("../../sdk-ts/contract/fixtures/", import.meta.url));
const PORT = Number(process.env.PORT ?? 4317);
const fx = (name) => JSON.parse(readFileSync(join(FIX, `${name}.json`), "utf8"));

const ROUTES = {
  "net sales last month": "kpi_scalar",
  "net sales": "kpi_scalar",
  "net sales this month": "kpi_scalar",
  "net sales by outlet last month": "breakdown",
  "net sales by outlet": "breakdown",
  "daily orders last week": "trend",
  "sales": "clarification",
  "secret numbers": "denied",
  "how often should the cash drawer be counted?": "rag",
  "why did net sales change last month": "why_change",
  "what is the food cost limit in the kitchen sop?": "policy_breach",
  "drop table orders": "abstained",
};
const CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data:",
  "font-src 'self'",
  "connect-src 'self'",
  "object-src 'none'",
  "base-uri 'none'",
  "frame-ancestors 'none'",
].join("; ");
const TYPES = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css", ".map": "application/json", ".json": "application/json" };
// Call log per test: pages are opened with ?t=<test id>; same-origin fetches send the page
// URL as Referer, so parallel tests never see each other's calls.
const calls = new Map();
const testOf = (req) => {
  try {
    return new URL(req.headers.referer ?? "").searchParams.get("t") ?? "";
  } catch {
    return "";
  }
};

function json(res, status, body) {
  res.writeHead(status, { "content-type": "application/json", "cache-control": "no-store" });
  res.end(JSON.stringify(body));
}

const EXPORT_OK = "e".repeat(31) + "1";
const EXPORT_DENIED = "e".repeat(31) + "2";

function answerFor(question) {
  const q = question.trim().toLowerCase();
  // SEC2-10: the breakdown answer, offered for export (one export works, one is refused).
  if (q === "exportable breakdown" || q === "export refused") {
    const r = structuredClone(fx("breakdown").response);
    r.request_id = q === "exportable breakdown" ? EXPORT_OK : EXPORT_DENIED;
    r.actions = [...r.actions, { type: "export", label: "Export data", dimension: null }];
    return r;
  }
  const name = ROUTES[q] ?? "abstained";
  return fx(name).response;
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url, `http://127.0.0.1:${PORT}`);
  let body = "";
  for await (const chunk of req) body += chunk;
  if (url.pathname.startsWith("/insights/")) {
    const t = testOf(req);
    if (!calls.has(t)) calls.set(t, []);
    calls.get(t).push({ method: req.method, path: url.pathname + url.search, body: body ? JSON.parse(body) : null, ctype: req.headers["content-type"] ?? null });
    const path = url.pathname.slice("/insights".length);
    if (req.method === "POST" && (path === "/ask" || path === "/ask/stream")) {
      const q = JSON.parse(body).question ?? "";
      if (q === "busy") return json(res, 429, { error: { code: "IF-EXEC-ADMISSION-RATE", message: "slow down" } });
      if (q === "boom") return json(res, 500, { error: { code: "IF-INTERNAL", message: "internal error" } });
      if (q === "signed out") return json(res, 401, { error: { code: "IF-AUTH-TOKEN-MISSING", message: "sign in" } });
      if (q === "slow") await new Promise((r) => setTimeout(r, 1500));
      const answer = answerFor(q === "slow" ? "net sales last month" : q);
      if (path === "/ask") return json(res, 200, answer);
      res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-store" });
      for (const e of fx("stream").events) {
        const { event, ...data } = e;
        const payload = event === "done" ? { response: answer } : data;
        res.write(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`);
        await new Promise((r) => setTimeout(r, 5));
      }
      return res.end();
    }
    if (req.method === "GET" && path === "/suggestions") {
      const prefix = (url.searchParams.get("prefix") ?? "").toLowerCase();
      const all = [
        ...fx("suggestions").suggestions,
        { text: "Net sales by outlet this month", kind: "verified_query", metric_ids: ["net_sales"] },
      ];
      return json(res, 200, { suggestions: all.filter((s) => s.text.toLowerCase().includes(prefix)) });
    }
    const how = /^\/answers\/([0-9a-f]{32})\/how$/.exec(path);
    if (req.method === "GET" && how) {
      const h = fx("how");
      return how[1] === h.request_id ? json(res, 200, h) : json(res, 404, { error: { code: "IF-REQUEST-UNKNOWN", message: "unknown request_id" } });
    }
    if (req.method === "POST" && /^\/answers\/[0-9a-f]{32}\/feedback$/.test(path)) return json(res, 200, { recorded: true });
    const exp = /^\/answers\/([0-9a-f]{32})\/export$/.exec(path);
    if (req.method === "GET" && exp) {
      if (exp[1] === EXPORT_DENIED) return json(res, 403, { error: { code: "IF-AUTH-EXPORT", message: "exporting this data is not permitted for you" } });
      res.writeHead(200, {
        "content-type": "text/csv; charset=utf-8",
        "content-disposition": `attachment; filename="insightflow-${exp[1].slice(0, 8)}-test.csv"`,
        "cache-control": "no-store",
      });
      return res.end("# insightflow_export: test\n# exported_by: mgr.south\noutlet,net_sales\nKoramangala,100\n");
    }
    return json(res, 404, { error: { code: "IF-REQUEST-UNKNOWN", message: "not found" } });
  }
  if (url.pathname === "/__calls") return json(res, 200, calls.get(url.searchParams.get("t") ?? "") ?? []);
  const rel = normalize(decodeURIComponent(url.pathname)).replace(/^([/\\])+/, "");
  if (rel.includes("..") || !/^(dist|dist-test|test\/pages)\//.test(rel)) {
    res.writeHead(404).end();
    return;
  }
  try {
    const data = readFileSync(join(ROOT, rel));
    const type = TYPES[extname(rel)] ?? "application/octet-stream";
    const headers = { "content-type": type, "x-content-type-options": "nosniff" };
    // ?nocsp exists only for the guard's negative-control test.
    if (type.startsWith("text/html") && !url.searchParams.has("nocsp")) headers["content-security-policy"] = CSP;
    res.writeHead(200, headers);
    res.end(data);
  } catch {
    res.writeHead(404).end();
  }
});

server.listen(PORT, "127.0.0.1", () => console.log(`ui test server on http://127.0.0.1:${PORT}`));
