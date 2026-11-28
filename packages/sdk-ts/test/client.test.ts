import assert from "node:assert/strict";
import { test } from "node:test";

import { InsightFlowSidecar } from "../src/client.js";
import { InsightFlowError } from "../src/errors.js";
import { decodeToken, fakeSidecar, fixture, SECRET, sendJson } from "./helpers.js";

const USER = { tenantId: "acme", userId: "mgr.south", roles: ["area_manager"] };

async function code(p: Promise<unknown> | (() => unknown)): Promise<string> {
  try {
    await (typeof p === "function" ? p() : p);
  } catch (e) {
    return (e as InsightFlowError).code;
  }
  return "none";
}

test("only loopback base URLs and strong secrets are accepted", async () => {
  for (const url of ["http://10.0.0.5:8765", "http://example.com", "ftp://127.0.0.1", "http://u:p@127.0.0.1", "nope"]) {
    assert.equal(await code(() => new InsightFlowSidecar({ baseUrl: url, secret: SECRET })), "IF-SDK-CONFIG", url);
  }
  assert.equal(await code(() => new InsightFlowSidecar({ baseUrl: "http://127.0.0.1:1", secret: "x" })), "IF-AUTH-WEAK-SECRET");
  for (const url of ["http://127.0.0.1:8765", "http://localhost:8765/", "http://[::1]:8765", "http://127.0.0.9:1"]) {
    new InsightFlowSidecar({ baseUrl: url, secret: SECRET });
  }
});

test("ask sends a fresh short-lived token and returns the validated response", async () => {
  const fx = fixture("kpi_scalar").response;
  const srv = await fakeSidecar((_req, res) => sendJson(res, 200, fx, { "x-correlation-id": "cid-1" }));
  try {
    const sc = new InsightFlowSidecar({ baseUrl: srv.url, secret: SECRET });
    const r = await sc.ask("net sales last month", { user: USER, conversationId: "c-1", correlationId: "cid-1" });
    assert.equal(r.request_id, fx.request_id);
    const call = srv.calls[0]!;
    assert.equal(call.url, "/v1/ask");
    assert.deepEqual(JSON.parse(call.body), { question: "net sales last month", conversation_id: "c-1" });
    assert.equal(call.headers["x-correlation-id"], "cid-1");
    const { claims } = decodeToken(String(call.headers.authorization).slice(7));
    assert.equal(claims.sub, "mgr.south");
    assert.equal(claims.exp - claims.iat, 60);
  } finally {
    await srv.close();
  }
});

test("a response that breaks the contract is a ContractError, not data", async () => {
  const bad = { ...fixture("kpi_scalar").response, status: "maybe" };
  const srv = await fakeSidecar((_req, res) => sendJson(res, 200, bad));
  try {
    const sc = new InsightFlowSidecar({ baseUrl: srv.url, secret: SECRET });
    assert.equal(await code(sc.ask("x", { user: USER })), "IF-SDK-CONTRACT");
  } finally {
    await srv.close();
  }
});

test("sidecar errors keep their code and status", async () => {
  const srv = await fakeSidecar((_req, res) =>
    sendJson(res, 429, { error: { code: "IF-EXEC-ADMISSION-RATE", message: "slow down" } }, { "x-correlation-id": "c9" }),
  );
  try {
    const sc = new InsightFlowSidecar({ baseUrl: srv.url, secret: SECRET });
    try {
      await sc.ask("x", { user: USER });
      assert.fail("no error");
    } catch (e) {
      const err = e as InsightFlowError;
      assert.equal(err.code, "IF-EXEC-ADMISSION-RATE");
      assert.equal(err.status, 429);
      assert.equal(err.correlationId, "c9");
      assert.equal(err.retryable, true);
    }
  } finally {
    await srv.close();
  }
});

test("timeouts, cancellation and an unreachable sidecar have distinct codes", async () => {
  const srv = await fakeSidecar(() => new Promise(() => undefined)); // never answers
  try {
    const sc = new InsightFlowSidecar({ baseUrl: srv.url, secret: SECRET, timeoutMs: 100 });
    assert.equal(await code(sc.ask("x", { user: USER })), "IF-SDK-TIMEOUT");
    const ac = new AbortController();
    setTimeout(() => ac.abort(), 20);
    assert.equal(await code(sc.ask("x", { user: USER, signal: ac.signal, timeoutMs: 5000 })), "IF-SDK-ABORTED");
  } finally {
    await srv.close();
  }
  const dead = new InsightFlowSidecar({ baseUrl: "http://127.0.0.1:9", secret: SECRET, timeoutMs: 2000 });
  assert.equal(await code(dead.suggestions({ user: USER })), "IF-SDK-UNAVAILABLE");
});

test("GETs retry once on a connection failure; POSTs never retry", async () => {
  let n = 0;
  const srv = await fakeSidecar((req, res) => {
    n += 1;
    if (n === 1) {
      req.socket.destroy(); // drop the connection before any response
      return;
    }
    sendJson(res, 200, { suggestions: [{ text: "Net sales this month", kind: "kpi", metric_ids: ["net_sales"] }] });
  });
  try {
    const sc = new InsightFlowSidecar({ baseUrl: srv.url, secret: SECRET });
    const s = await sc.suggestions({ user: USER, prefix: "net", limit: 3 });
    assert.equal(s[0]?.text, "Net sales this month");
    assert.equal(srv.calls.at(-1)?.url, "/v1/suggestions?prefix=net&limit=3");
    n = 0;
    assert.equal(await code(sc.ask("x", { user: USER })), "IF-SDK-UNAVAILABLE");
    assert.equal(n, 1);
  } finally {
    await srv.close();
  }
});

test("askStream yields events in order and ends with the validated response", async () => {
  const events = fixture("stream").events as Array<Record<string, unknown>>;
  const srv = await fakeSidecar((_req, res) => {
    res.writeHead(200, { "content-type": "text/event-stream" });
    for (const e of events) {
      const { event, ...data } = e;
      res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
    }
    res.end();
  });
  try {
    const sc = new InsightFlowSidecar({ baseUrl: srv.url, secret: SECRET });
    const got = [];
    for await (const e of sc.askStream("orders by outlet last month", { user: USER })) got.push(e);
    assert.deepEqual(got.map((e) => e.event), events.map((e) => e.event));
    const done = got.at(-1)!;
    assert.equal(done.event, "done");
    assert.equal((done as any).response.status, "answered");
  } finally {
    await srv.close();
  }
});

test("a stream that stops early is an error", async () => {
  const srv = await fakeSidecar((_req, res) => {
    res.writeHead(200, { "content-type": "text/event-stream" });
    res.end("event: accepted\ndata: {}\n\n");
  });
  try {
    const sc = new InsightFlowSidecar({ baseUrl: srv.url, secret: SECRET });
    const it = sc.askStream("x", { user: USER });
    assert.equal(await code((async () => { for await (const _ of it) { /* drain */ } })()), "IF-SDK-STREAM-ENDED");
  } finally {
    await srv.close();
  }
});

test("input is validated before any call", async () => {
  const sc = new InsightFlowSidecar({ baseUrl: "http://127.0.0.1:9", secret: SECRET });
  assert.equal(await code(sc.ask("  ", { user: USER })), "IF-REQUEST-INVALID");
  assert.equal(await code(sc.ask("x".repeat(2001), { user: USER })), "IF-REQUEST-INVALID");
  assert.equal(await code(sc.howCalculated("../etc", { user: USER })), "IF-REQUEST-UNKNOWN");
  assert.equal(await code(sc.ask("x", { user: USER, correlationId: "bad id" })), "IF-REQUEST-INVALID");
});
