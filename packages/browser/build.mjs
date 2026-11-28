// Builds @insightflow/browser: dist/insightflow-browser.js (ESM) + dist/duckdb/ (the DuckDB-WASM
// module and worker, served by the host; no CDN) + dist/types.
import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync, rmSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";

import { build } from "esbuild";

const require = createRequire(import.meta.url);
rmSync("dist", { recursive: true, force: true });
mkdirSync("dist/duckdb", { recursive: true });
await build({
  entryPoints: ["src/index.ts"],
  outfile: "dist/insightflow-browser.js",
  bundle: true,
  format: "esm",
  target: ["es2022", "chrome113", "firefox130", "safari17"],
  minify: true,
  sourcemap: true,
  legalComments: "linked",
  logLevel: "warning",
});
const wasmDir = dirname(require.resolve("@duckdb/duckdb-wasm/dist/duckdb-eh.wasm"));
for (const f of ["duckdb-eh.wasm", "duckdb-browser-eh.worker.js"]) copyFileSync(join(wasmDir, f), join("dist/duckdb", f));
execFileSync(process.execPath, [require.resolve("typescript/bin/tsc"), "-p", "tsconfig.json"], { stdio: "inherit" });
console.log("built dist/insightflow-browser.js, dist/duckdb/, dist/types");
