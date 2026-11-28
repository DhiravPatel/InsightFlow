// Loopback static server for the browser-profile tests. CSP: everything from 'self'; WASM
// compilation allowed ('wasm-unsafe-eval'), JavaScript eval is not; connect-src 'self'.
import { readFileSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const PORT = Number(process.env.PORT ?? 4319);
const CSP = "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; connect-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'none'";
const TYPES = { ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".wasm": "application/wasm", ".json": "application/json", ".map": "application/json", ".parquet": "application/octet-stream", ".sig": "text/plain" };

createServer((req, res) => {
  const url = new URL(req.url, `http://127.0.0.1:${PORT}`);
  const rel = normalize(decodeURIComponent(url.pathname)).replace(/^([/\\])+/, "");
  if (rel.includes("..") || !/^(dist|test\/pages|test\/fixture)\//.test(rel)) {
    res.writeHead(404).end();
    return;
  }
  try {
    const data = readFileSync(join(ROOT, rel));
    const type = TYPES[extname(rel)] ?? "application/octet-stream";
    const headers = { "content-type": type, "x-content-type-options": "nosniff", "cache-control": "no-store" };
    if (type.startsWith("text/html")) headers["content-security-policy"] = CSP;
    res.writeHead(200, headers);
    res.end(data);
  } catch {
    res.writeHead(404).end();
  }
}).listen(PORT, "127.0.0.1", () => console.log(`browser test server on ${PORT}`));
