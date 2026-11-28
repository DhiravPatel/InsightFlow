// Example Node host (T2: sidecar + @insightflow/sdk). Demo login only: see examples/shared/README.md.
// Needs the SDK built (make ts-build). Uses node:http so it has no dependency beyond the SDK.
import { readFileSync } from "node:fs";
import { createServer } from "node:http";

import { createAskHandler, InsightFlowSidecar, toNodeListener } from "../../packages/sdk-ts/dist/src/index.js";

const SHARED = new URL("../shared/", import.meta.url);
const BUNDLE = new URL("../../packages/ui/dist/insight-ask.js", import.meta.url);
const users = JSON.parse(readFileSync(process.env.IF_USERS, "utf8"));
const toSdk = (u) => ({ tenantId: u.tenant_id, userId: u.user_id, roles: u.roles ?? [], timezone: u.timezone ?? "UTC" });

const sidecar = new InsightFlowSidecar({ baseUrl: process.env.IF_SIDECAR_URL, secret: process.env.IF_SIDECAR_SECRET });
const insights = toNodeListener(
  createAskHandler({
    sidecar,
    basePath: "/insights",
    getUser: (_req, { req }) => {
      const who = /(?:^|; )demo_user=([^;]+)/.exec(req.headers.cookie ?? "")?.[1];
      return who && users[who] ? toSdk(users[who]) : null; // a real host: its own session
    },
  }),
);

const send = (res, type, body) => {
  res.writeHead(200, { "content-type": type, "cache-control": "no-store" });
  res.end(body);
};

createServer((req, res) => {
  const url = new URL(req.url, "http://localhost");
  if (url.pathname.startsWith("/insights/")) return void insights(req, res);
  if (url.pathname === "/login") {
    const who = url.searchParams.get("as") ?? "";
    res.writeHead(303, { location: "/", ...(users[who] ? { "set-cookie": `demo_user=${who}; Path=/; SameSite=Lax` } : {}) });
    return void res.end();
  }
  if (url.pathname === "/") return send(res, "text/html; charset=utf-8", readFileSync(new URL("index.html", SHARED)));
  if (url.pathname === "/static/insight-ask.js") return send(res, "text/javascript", readFileSync(BUNDLE));
  if (url.pathname === "/static/who.js") return send(res, "text/javascript", readFileSync(new URL("who.js", SHARED)));
  res.writeHead(404).end();
}).listen(Number(process.env.PORT ?? 8001), "127.0.0.1", () => console.log("listening"));
