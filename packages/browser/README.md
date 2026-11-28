# @insightflow/browser

The browser-only profile (Topology T5): answer a small, pre-authorized set of questions
entirely in the user's tab, for kiosks, demos and offline use. DuckDB-WASM runs the SQL. No
server is called after the extract is downloaded, and the page holds no secret.

## 1. On the server: build a signed extract for one user

```sh
insightflow extract keygen --out keys/          # once; keep keys/extract-signing.pem private
insightflow extract build --config insightflow.yaml --source pos_duck \
  --tenant acme --user mgr.south --role area_manager \
  --key keys/extract-signing.pem --out public/extracts/mgr-south/ --ttl-hours 8
```

Questions come from the user's suggestions by default, or repeat `--question`. Each one is
compiled exactly as the server would run it: authorized for the user, with their row scope,
in the DuckDB dialect.

Each table is exported already filtered to the user's scope. Only the columns the questions
read are included. The files are typed CSV; the reason is ADR-051. A manifest with expiry,
file hashes and the compiled SQL is signed with Ed25519. Above 200 MB (`--max-mb`) the build
refuses.

## 2. In the page

```js
import { loadExtract, openEngine } from "/static/insightflow-browser.js";

const publicKey = await (await fetch("/static/extract-public.jwk.json")).json();
const extract = await loadExtract("/extracts/mgr-south/", { publicKey });
const engine = await openEngine(extract, {
  mainModule: "/static/duckdb/duckdb-eh.wasm",          // copy dist/duckdb/ to your static files
  mainWorker: "/static/duckdb/duckdb-browser-eh.worker.js",
});
const answer = await engine.ask("net sales by outlet last month");
// { status: "answered", columns: ["outlet", "net_sales"], rows: [...], window, certified }
```

`loadExtract` refuses with a stable `code`:

| Code | Cause |
|---|---|
| `IF-EXTRACT-SIGNATURE` | the signature does not verify against the public key |
| `IF-EXTRACT-EXPIRED` | the extract is past its expiry |
| `IF-EXTRACT-TOO-LARGE` | the extract is over the size cap |
| `IF-EXTRACT-HASH` | a file's SHA-256 differs from the manifest |
| `IF-EXTRACT-KEY` | the public key is not an Ed25519 JWK |

Questions that are not in the extract return `{ status: "unsupported" }`. The engine never
downloads DuckDB extensions: autoload and autoinstall are off.

Page CSP: `script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; connect-src 'self'`.

## Tests

`make ts-test` runs the parity suite. It checks that the three principals' extracts give the
same answers as the server, 18 of 18, in Chromium. It also covers refusals of tampered,
re-keyed, expired and oversize extracts, and that no request leaves the origin.
