// Builds @insightflow/ui (UI-02: everything served by the host, no CDN):
//   dist/index.js         ESM library for React hosts (react, vega and the SDK stay external)
//   dist/insight-ask.js   self-contained Web Component (React, vega, styles bundled)
//   dist/styles.css       styles for the React build
//   dist/types/           declarations (tsc)
//   dist-test/harness.js  React test page bundle (Playwright suite only)
import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync, rmSync } from "node:fs";
import { createRequire } from "node:module";

import { build } from "esbuild";

rmSync("dist", { recursive: true, force: true });
mkdirSync("dist", { recursive: true });

const common = {
  bundle: true,
  format: "esm",
  target: ["es2022", "chrome111", "firefox111", "safari16.4"],
  legalComments: "linked",
  sourcemap: true,
  logLevel: "warning",
  define: { "process.env.NODE_ENV": '"production"' },
};

await build({
  ...common,
  entryPoints: ["src/index.ts"],
  outfile: "dist/index.js",
  external: ["react", "react-dom", "react/jsx-runtime", "vega", "vega-lite", "vega-embed", "vega-interpreter", "@insightflow/sdk", "@insightflow/sdk/*"],
});

await build({
  ...common,
  entryPoints: ["src/web-component.tsx"],
  outfile: "dist/insight-ask.js",
  minify: true,
  loader: { ".css": "text" },
});

copyFileSync("src/styles.css", "dist/styles.css");

await build({
  ...common,
  entryPoints: ["test/harness.tsx"],
  outfile: "dist-test/harness.js",
  loader: { ".css": "text" },
});

const tsc = createRequire(import.meta.url).resolve("typescript/bin/tsc");
execFileSync(process.execPath, [tsc, "-p", "tsconfig.json"], { stdio: "inherit" });
console.log("built dist/index.js, dist/insight-ask.js, dist/styles.css, dist/types, dist-test/harness.js");
