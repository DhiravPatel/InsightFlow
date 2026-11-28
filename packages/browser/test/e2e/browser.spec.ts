/**
 * IF-SYS-116 V01-V04: signed extracts load in DuckDB-WASM and reproduce the server's answers
 * (parity within extract scope); unsigned, tampered, expired or oversize extracts are refused;
 * no request leaves the page's origin.
 */
import { readFileSync } from "node:fs";

import { expect, type Page, test } from "@playwright/test";

const ORIGIN = "http://127.0.0.1:4319";
const FIX = new URL("../fixture/", import.meta.url);
const expected = JSON.parse(readFileSync(new URL("expected.json", FIX), "utf8")) as Record<string, Record<string, { columns: string[]; rows: unknown[][] }>>;
const pub = JSON.parse(readFileSync(new URL("public.jwk.json", FIX), "utf8"));
const other = JSON.parse(readFileSync(new URL("other.jwk.json", FIX), "utf8"));

// Requests are observed, not intercepted: Playwright's request interception breaks
// DuckDB-WASM's module instantiation in its worker. The page CSP (connect-src 'self') blocks
// any off-origin fetch anyway; both requests and CSP violations are checked after each test.
const offsite: string[] = [];
test.beforeEach(async ({ page, context }) => {
  offsite.length = 0;
  context.on("request", (r) => {
    if (!r.url().startsWith(ORIGIN) && !r.url().startsWith("blob:") && !r.url().startsWith("data:")) offsite.push(r.url());
  });
  page.on("pageerror", (e) => offsite.push(`pageerror: ${e}`));
  await page.addInitScript(() => {
    (window as unknown as { __csp: string[] }).__csp = [];
    document.addEventListener("securitypolicyviolation", (e) => (window as unknown as { __csp: string[] }).__csp.push(`${e.violatedDirective} ${e.blockedURI}`));
  });
  await page.goto("/test/pages/index.html");
});
test.afterEach(async ({ page }) => {
  expect(offsite).toEqual([]);
  expect(await page.evaluate(() => (window as unknown as { __csp: string[] }).__csp)).toEqual([]);
});

async function load(page: Page, dir: string, key: unknown, opts: Record<string, unknown> = {}): Promise<unknown> {
  return page.evaluate(
    async ([dir, key, opts]) => {
      const m = await import("/dist/insightflow-browser.js");
      try {
        const x = await m.loadExtract(`/test/fixture/${dir}/`, { publicKey: key, ...opts });
        return { ok: true, user: x.manifest.user_id, files: x.files.size, queries: x.manifest.queries.length };
      } catch (e) {
        return { ok: false, code: (e as { code?: string }).code };
      }
    },
    [dir, key, opts] as const,
  );
}

for (const [dir, user] of [["good", "vp.ops"], ["manager", "mgr.south"], ["frontline", "fl.koramangala"]] as const) {
  test(`parity: ${user}'s extract answers every question like the server`, async ({ page }) => {
    const result = await page.evaluate(
      async ([dir, key]) => {
        const m = await import("/dist/insightflow-browser.js");
        const extract = await m.loadExtract(`/test/fixture/${dir}/`, { publicKey: key });
        const engine = await m.openEngine(extract, { mainModule: "/dist/duckdb/duckdb-eh.wasm", mainWorker: "/dist/duckdb/duckdb-browser-eh.worker.js" });
        const out: Record<string, unknown> = {};
        for (const q of extract.manifest.queries) out[q.question] = await engine.ask(q.question.toUpperCase());
        out["__unsupported"] = await engine.ask("why did net sales drop last month");
        await engine.close();
        return { user: extract.manifest.user_id, out };
      },
      [dir, pub] as const,
    );
    expect(result.user).toBe(user);
    const answers = result.out as Record<string, { status: string; columns: string[]; rows: unknown[][] }>;
    let checked = 0;
    for (const [q, want] of Object.entries(expected[dir]!)) {
      const got = answers[q]!;
      expect(got.status, q).toBe("answered");
      expect(got.columns, q).toEqual(want.columns);
      expect(got.rows.length, q).toBe(want.rows.length);
      got.rows.forEach((row, i) =>
        row.forEach((v, j) => {
          const w = want.rows[i]![j];
          if (typeof w === "number") expect(Math.abs((v as number) - w), `${q} [${i}][${j}]`).toBeLessThan(1e-6);
          else expect(v, `${q} [${i}][${j}]`).toEqual(w);
        }),
      );
      checked++;
    }
    expect(checked).toBe(6);
    expect((answers["__unsupported"] as { status: string }).status).toBe("unsupported");
  });
}

test("scope differs by principal: the frontline extract only holds one outlet", async ({ page }) => {
  const outlets = await page.evaluate(async (key) => {
    const m = await import("/dist/insightflow-browser.js");
    const x = await m.loadExtract("/test/fixture/frontline/", { publicKey: key });
    const e = await m.openEngine(x, { mainModule: "/dist/duckdb/duckdb-eh.wasm", mainWorker: "/dist/duckdb/duckdb-browser-eh.worker.js" });
    const a = await e.ask("net sales by outlet last month");
    await e.close();
    return a.rows;
  }, pub);
  expect(outlets).toHaveLength(1);
});

test("refuses tampered, re-keyed, expired and oversize extracts", async ({ page }) => {
  expect(await load(page, "tampered-manifest", pub)).toEqual({ ok: false, code: "IF-EXTRACT-SIGNATURE" });
  expect(await load(page, "good", other)).toEqual({ ok: false, code: "IF-EXTRACT-SIGNATURE" });
  expect(await load(page, "tampered-file", pub)).toEqual({ ok: false, code: "IF-EXTRACT-HASH" });
  expect(await load(page, "expired", pub)).toEqual({ ok: false, code: "IF-EXTRACT-EXPIRED" });
  expect(await load(page, "good", pub, { maxBytes: 1000 })).toEqual({ ok: false, code: "IF-EXTRACT-TOO-LARGE" });
  expect(await load(page, "good", { kty: "OKP", crv: "Ed25519" })).toEqual({ ok: false, code: "IF-EXTRACT-KEY" });
  expect(await load(page, "good", pub)).toMatchObject({ ok: true, user: "vp.ops", files: 4, queries: 6 });
});

test("negative control: an off-origin fetch is blocked by the CSP and recorded", async ({ page }) => {
  await page.evaluate(() => fetch("https://extensions.duckdb.org/x.wasm").catch(() => undefined));
  await expect.poll(() => page.evaluate(() => (window as unknown as { __csp: string[] }).__csp)).toContain("connect-src https://extensions.duckdb.org/x.wasm");
  await page.evaluate(() => ((window as unknown as { __csp: string[] }).__csp = []));
});
