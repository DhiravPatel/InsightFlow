# @insightflow/sdk

Server-side client for the InsightFlow **sidecar** (Topology T2). It is for Node backends
(Express, Next.js, Fastify, ...) that cannot embed the Python library. Requires Node >= 20 and
has no runtime dependencies. **Do not ship this package to browsers**: browsers use
`@insightflow/ui`, which talks to your own backend route.

## 1. Run the sidecar next to your app

```sh
export IF_SIDECAR_SECRET="$(openssl rand -hex 32)"     # shared with your Node app only
insightflow sidecar --config insightflow.yaml --port 8765   # loopback only; or --uds /run/if.sock
```

The sidecar refuses non-loopback binds, requests from browsers (any `Origin` header), and
identity in request bodies.

## 2. Call it from your backend

```ts
import { InsightFlowSidecar } from "@insightflow/sdk";

const sidecar = new InsightFlowSidecar({
  baseUrl: "http://127.0.0.1:8765",
  secret: process.env.IF_SIDECAR_SECRET!,
});

// `user` comes from YOUR authenticated session, never from the request.
const user = { tenantId: "acme", userId: session.userId, roles: session.roles, timezone: "Asia/Kolkata" };
const answer = await sidecar.ask("net sales last month", { user, conversationId: session.id });
console.log(answer.status, answer.answer, answer.kpis);

for await (const e of sidecar.askStream("why did net sales drop last week", { user })) {
  if (e.event === "done") render(e.response);
}
```

Every call signs a fresh HS256 context token that lives 60 s; the sidecar caps tokens at
15 min. Responses are validated against contract 2.0 before they are returned, and a
mismatch throws `ContractError`. Errors are `InsightFlowError` with a stable `code`, for
example:

- `IF-AUTH-TOKEN-EXPIRED`
- `IF-EXEC-ADMISSION-RATE`
- `IF-SDK-TIMEOUT`
- `IF-SDK-UNAVAILABLE`

Only GETs are retried, once, and only when no response arrived.

## 3. Give `<InsightAsk>` a route

```ts
import { createAskHandler, toNodeListener } from "@insightflow/sdk";

const handler = createAskHandler({
  sidecar,
  getUser: (_req, { req }) => req.session?.insightUser ?? null,   // null -> 401
});
app.use("/insights", toNodeListener(handler));          // Express

// Next.js (app/insights/[...path]/route.ts):
// const handler = createAskHandler({ sidecar, basePath: "/insights", getUser });
// export { handler as GET, handler as POST };
```

The handler takes identity only from `getUser`, and forwards only `question` and
`conversation_id` (or the feedback fields). It also enforces:

- POSTs must be JSON;
- a browser `Origin` must be the page's own origin, or one listed in `allowedOrigins`;
- bodies are capped at 16 KiB;
- responses carry `cache-control: no-store` and `x-content-type-options: nosniff`.

## Contract

`@insightflow/sdk/contract` is browser-safe. It holds:

- the response types generated from the Python models (`contract.generated.ts`);
- the JSON Schema;
- `parseAskResponse` and the SSE parser.

Run `make contract` to regenerate it; CI runs `make contract-check`.
