// IF-SYS-114-V04 "bundle contains no CDN URL": static scan of the shipped bundles.
// Fails on any known CDN host, any remote module import, and any stylesheet/font/script URL
// pointing off-origin. Other URL strings (SVG namespaces, licence and author links, React's
// error-decoder link) are listed for review but are never fetched; the Playwright suite
// proves that at runtime (every request is checked, and pages run under connect-src 'self').
import { readFileSync } from "node:fs";

const FILES = ["dist/insight-ask.js", "dist/index.js", "dist/styles.css"];
const CDN = /(unpkg\.com|jsdelivr\.net|cdnjs\.cloudflare\.com|esm\.sh|esm\.run|skypack\.dev|jspm\.io|ga\.jspm\.io|fonts\.googleapis\.com|fonts\.gstatic\.com|ajax\.googleapis\.com|cdn\.[a-z0-9-]+\.[a-z]+|code\.jquery\.com|stackpath\.bootstrapcdn\.com)/i;
const REMOTE_IMPORT = /(import\s*\(\s*["'`]https?:|from\s*["'`]https?:|@import\s+(url\()?["']?https?:|url\(\s*["']?https?:|src\s*=\s*["']https?:)/i;
const NOT_FETCHED = new Set(["www.w3.org", "github.com", "react.dev", "json-schema.org", "vega.github.io", "idl.cs.washington.edu", "www.domoritz.de", "jheer.org", "arvindsatya.com", "kanitw.yellowpigz.com"]);

let failed = false;
for (const f of FILES) {
  const text = readFileSync(f, "utf8");
  const cdn = text.match(new RegExp(CDN, "gi")) ?? [];
  const imports = text.match(new RegExp(REMOTE_IMPORT, "gi")) ?? [];
  const hosts = new Set((text.match(/https?:\/\/[a-zA-Z0-9.-]+/g) ?? []).map((u) => u.replace(/^https?:\/\//, "")));
  const unknown = [...hosts].filter((h) => !NOT_FETCHED.has(h));
  console.log(`${f}: ${(text.length / 1024).toFixed(0)} KiB, CDN refs ${cdn.length}, remote imports ${imports.length}, URL hosts ${[...hosts].sort().join(", ") || "none"}`);
  if (cdn.length || imports.length) {
    failed = true;
    console.error(`  FAIL ${f}: ${[...new Set([...cdn, ...imports])].join(", ")}`);
  }
  if (unknown.length) {
    failed = true;
    console.error(`  FAIL ${f}: unreviewed URL host(s) ${unknown.join(", ")}; review and add to NOT_FETCHED if they are never fetched`);
  }
}
if (failed) process.exit(1);
console.log("bundle check: no CDN, no remote imports");
