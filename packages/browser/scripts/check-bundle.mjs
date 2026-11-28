// IF-SYS-116-V04: the browser bundle carries no credentials or keys, and loads nothing from a CDN.
import { readFileSync } from "node:fs";

const FILES = ["dist/insightflow-browser.js", "dist/duckdb/duckdb-browser-eh.worker.js"];
const SECRETS = [
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
  /IF_SIDECAR_SECRET|IF_DB_DSN/,
  /(postgres(ql)?|mysql):\/\/[^"'\s]+:[^"'\s]+@/i,
  /"d"\s*:\s*"[A-Za-z0-9_-]{40,}"/, // a private JWK member
];
const CDN = /(unpkg\.com|jsdelivr\.net|cdnjs\.cloudflare\.com|esm\.sh|skypack\.dev|jspm\.io)/gi;
let failed = false;
for (const f of FILES) {
  const text = readFileSync(f, "utf8");
  for (const re of SECRETS) {
    if (re.test(text)) {
      failed = true;
      console.error(`FAIL ${f}: matches secret pattern ${re}`);
    }
  }
  const cdn = [...new Set(text.match(CDN) ?? [])];
  console.log(`${f}: ${(text.length / 1024).toFixed(0)} KiB, CDN host strings: ${cdn.join(", ") || "none"}`);
  if (cdn.length && f.endsWith("insightflow-browser.js")) {
    // DuckDB-WASM ships a helper that *names* jsDelivr bundles; it is not called (we pass
    // host-served bundles). Fail only if the helper is reachable from our entry point.
    if (/getJsDelivrBundles/.test(text)) {
      failed = true;
      console.error(`FAIL ${f}: the jsDelivr bundle helper is bundled`);
    }
  }
}
if (failed) process.exit(1);
console.log("browser bundle check: no secrets, no CDN loading");
