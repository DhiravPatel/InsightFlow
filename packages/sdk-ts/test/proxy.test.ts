import assert from "node:assert/strict";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { test } from "node:test";

import { InsightFlowSidecar } from "../src/client.js";
import { toNodeListener } from "../src/node.js";
import { createAskHandler } from "../src/proxy.js";
import { decodeToken, fakeSidecar, fixture, SECRET, sendJson } from "./helpers.js";

const USER = { tenantId: "acme", userId: "mgr.south", roles: ["area_manager"] };
const RID = "0123456789abcdef0123456789abcdef";

async function setup(getUser: (r: Request) => any = () => USER) {
  const srv = await fakeSidecar((req, res) => {
    if (req.url === "/v1/ask") return sendJson(res, 200, fixture("kpi_scalar").response);
    if (req.url?.startsWith("/v1/suggestions")) return sendJson(res, 200, { suggestions: [] });
    if (req.url === `/v1/answers/${RID}/how`) return sendJson(res, 200, fixture("how"));
    if (req.url === `/v1/answers/${RID}/feedback`) return sendJson(res, 200, { recorded: true });
    if (req.url === "/v1/ask/stream") {
      res.writeHead(200, { "content-type": "text/event-stream" });
      return res.end('event: accepted\ndata: {}\n\n');
    }
    sendJson(res, 404, { error: { code: "IF-REQUEST-UNKNOWN", message: "nf" } });
  });
  const sidecar = new InsightFlowSidecar({ baseUrl: srv.url, secret: SECRET });
  const handler = createAskHandler({ sidecar, basePath: "/insights", getUser, allowedOrigins: ["https://admin.example.invalid"] });
  return { srv, handler };
}

const post = (path: string, body: unknown, headers: Record<string, string> = {}) =>
  new Request(`https://app.example.invalid/insights${path}`, {
    method: "POST",
    headers: { "content-type": "application/json", ...headers },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });

test("identity comes only from the host session; body identity fields are dropped", async () => {
  const { srv, handler } = await setup();
  try {
    const res = await handler(post("/ask", { question: "net sales", tenant_id: "evil", roles: ["governance"], user: { userId: "ceo" } }));
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("cache-control"), "no-store");
    assert.equal(res.headers.get("x-content-type-options"), "nosniff");
    const call = srv.calls[0]!;
    assert.deepEqual(JSON.parse(call.body), { question: "net sales" });
    const { claims } = decodeToken(String(call.headers.authorization).slice(7));
    assert.equal(claims.tenant_id, "acme");
    assert.deepEqual(claims.roles, ["area_manager"]);
  } finally {
    await srv.close();
  }
});

test("not signed in is 401 and nothing reaches the sidecar", async () => {
  const { srv, handler } = await setup(() => null);
  try {
    const res = await handler(post("/ask", { question: "x" }));
    assert.equal(res.status, 401);
    assert.equal(srv.calls.length, 0);
  } finally {
    await srv.close();
  }
});

test("CSRF: foreign origins and non-JSON posts are refused", async () => {
  const { srv, handler } = await setup();
  try {
    assert.equal((await handler(post("/ask", { question: "x" }, { origin: "https://evil.example.invalid" }))).status, 403);
    assert.equal((await handler(post("/ask", { question: "x" }, { origin: "https://app.example.invalid" }))).status, 200);
    assert.equal((await handler(post("/ask", { question: "x" }, { origin: "https://admin.example.invalid" }))).status, 200);
    assert.equal((await handler(post("/ask", "question=x", { "content-type": "application/x-www-form-urlencoded" }))).status, 415);
    assert.equal((await handler(post("/ask", "question=x", { "content-type": "text/plain" }))).status, 415);
  } finally {
    await srv.close();
  }
});

test("bodies are size-capped and must be JSON objects", async () => {
  const { srv, handler } = await setup();
  try {
    assert.equal((await handler(post("/ask", { question: "x".repeat(20_000) }))).status, 413);
    assert.equal((await handler(post("/ask", "[1,2]"))).status, 400);
    assert.equal((await handler(post("/ask", "{oops"))).status, 400);
    assert.equal(srv.calls.length, 0);
  } finally {
    await srv.close();
  }
});

test("routes: suggestions, how, feedback, stream; unknown paths and methods", async () => {
  const { srv, handler } = await setup();
  try {
    const get = (p: string) => handler(new Request(`https://app.example.invalid/insights${p}`));
    assert.equal((await get("/suggestions?prefix=net&limit=3&tenant=evil")).status, 200);
    assert.equal(srv.calls.at(-1)?.url, "/v1/suggestions?prefix=net&limit=3");
    assert.deepEqual(await (await get(`/answers/${RID}/how`)).json(), fixture("how"));
    const fb = await handler(post(`/answers/${RID}/feedback`, { rating: "up", user_id: "x" }));
    assert.equal(fb.status, 200);
    assert.deepEqual(JSON.parse(srv.calls.at(-1)!.body), { rating: "up" });
    const st = await handler(post("/ask/stream", { question: "x" }));
    assert.equal(st.headers.get("content-type"), "text/event-stream");
    assert.match(await st.text(), /event: accepted/);
    assert.equal((await get("/explain")).status, 404); // analysts use the sidecar directly
    assert.equal((await get(`/answers/not-an-id/how`)).status, 404);
    assert.equal((await handler(new Request("https://app.example.invalid/elsewhere"))).status, 404);
    assert.equal((await handler(new Request("https://app.example.invalid/insights/ask", { method: "DELETE" }))).status, 405);
  } finally {
    await srv.close();
  }
});

test("sidecar down maps to 502 with a stable code", async () => {
  const sidecar = new InsightFlowSidecar({ baseUrl: "http://127.0.0.1:9", secret: SECRET, timeoutMs: 2000 });
  const handler = createAskHandler({ sidecar, getUser: () => USER });
  const res = await handler(new Request("https://app.example.invalid/ask", { method: "POST", headers: { "content-type": "application/json" }, body: '{"question":"x"}' }));
  assert.equal(res.status, 502);
  assert.equal(((await res.json()) as any).error.code, "IF-SDK-UNAVAILABLE");
});

test("toNodeListener serves the handler on node:http and passes the Node request", async () => {
  const { srv, handler } = await setup();
  let sawReq = false;
  const sidecar = new InsightFlowSidecar({ baseUrl: srv.url, secret: SECRET });
  const h = createAskHandler<{ req: any }>({
    sidecar,
    basePath: "/insights",
    getUser: (_r, platform) => {
      sawReq = platform.req.headers["x-session"] === "abc";
      return sawReq ? USER : null;
    },
  });
  const app = createServer(toNodeListener(h as any));
  await new Promise<void>((r) => app.listen(0, "127.0.0.1", r));
  const { port } = app.address() as AddressInfo;
  try {
    const res = await fetch(`http://127.0.0.1:${port}/insights/ask`, {
      method: "POST",
      headers: { "content-type": "application/json", "x-session": "abc" },
      body: JSON.stringify({ question: "net sales" }),
    });
    assert.equal(res.status, 200);
    assert.equal(((await res.json()) as any).contract_version, "2.0");
    assert.equal(sawReq, true);
  } finally {
    app.closeAllConnections();
    await new Promise<void>((r) => app.close(() => r()));
    await srv.close();
    void handler;
  }
});
