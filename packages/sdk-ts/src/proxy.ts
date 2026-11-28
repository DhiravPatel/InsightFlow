/**
 * Browser-facing endpoint for `<InsightAsk>` that a Node host mounts in its own app
 * (XIII.2 step 8). The browser talks only to the host; the host authenticates the user from
 * its own session (`getUser`), and forwards to the loopback sidecar with a signed token.
 *
 *   // Next.js route handler: app/insights/[...path]/route.ts
 *   const handler = createAskHandler({ sidecar, basePath: "/insights", getUser: sessionUser });
 *   export const GET = handler, POST = handler;
 *
 * Routes, relative to `basePath`:
 *   POST /ask    POST /ask/stream    GET /suggestions?prefix=&limit=
 *   GET  /answers/:requestId/how    POST /answers/:requestId/feedback
 *
 * Protections: identity only from `getUser`; request bodies are reduced to an allow-list of
 * fields; state-changing requests must be `application/json` and, when the browser sends an
 * Origin, it must be the request's own origin or one of `allowedOrigins` (CSRF); bodies are
 * size-capped; responses are `no-store` and `nosniff`. `explain` is not exposed to browsers.
 */
import type { InsightFlowSidecar, RawResponse } from "./client.js";
import { InsightFlowError } from "./errors.js";
import type { UserContextInput } from "./types.js";

export interface AskHandlerOptions<P = unknown> {
  readonly sidecar: InsightFlowSidecar;
  /** Resolve the signed-in user from the host session; `null` means not signed in (401). */
  readonly getUser: (request: Request, platform: P) => UserContextInput | null | Promise<UserContextInput | null>;
  /** URL prefix the handler is mounted under, e.g. "/insights" (default ""). */
  readonly basePath?: string;
  /** Extra origins allowed to call (default: same origin only). */
  readonly allowedOrigins?: readonly string[];
  /** Maximum request body (default 16 KiB). */
  readonly maxBodyBytes?: number;
  /** Per-call deadline forwarded to the sidecar client. */
  readonly timeoutMs?: number;
}

export type AskHandler<P = unknown> = (request: Request, platform?: P) => Promise<Response>;

const ASK_FIELDS = ["question", "conversation_id"] as const;
const FEEDBACK_FIELDS = ["rating", "reason", "comment"] as const;
const SECURITY_HEADERS = {
  "cache-control": "no-store",
  "x-content-type-options": "nosniff",
  "referrer-policy": "no-referrer",
} as const;

function json(status: number, body: unknown, extra: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8", ...SECURITY_HEADERS, ...extra },
  });
}

function fail(status: number, code: string, message: string): Response {
  return json(status, { error: { code, message } });
}

async function readBody(request: Request, max: number): Promise<Record<string, unknown>> {
  const declared = request.headers.get("content-length");
  if (declared !== null && Number(declared) > max) {
    throw new InsightFlowError("IF-REQUEST-TOO-LARGE", "request body is too large", 413);
  }
  const reader = request.body?.getReader();
  const chunks: Uint8Array[] = [];
  let size = 0;
  if (reader) {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > max) {
        await reader.cancel();
        throw new InsightFlowError("IF-REQUEST-TOO-LARGE", "request body is too large", 413);
      }
      chunks.push(value);
    }
  }
  let doc: unknown;
  try {
    doc = JSON.parse(new TextDecoder().decode(Buffer.concat(chunks)) || "{}");
  } catch {
    throw new InsightFlowError("IF-REQUEST-INVALID", "request body is not valid JSON", 400);
  }
  if (typeof doc !== "object" || doc === null || Array.isArray(doc)) {
    throw new InsightFlowError("IF-REQUEST-INVALID", "request body must be a JSON object", 400);
  }
  return doc as Record<string, unknown>;
}

function pick(doc: Record<string, unknown>, fields: readonly string[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const f of fields) if (doc[f] !== undefined) out[f] = doc[f];
  return out;
}

function forward(raw: RawResponse): Response {
  const headers: Record<string, string> = { ...SECURITY_HEADERS };
  const ctype = raw.headers.get("content-type");
  if (ctype) headers["content-type"] = ctype;
  if (raw.correlationId) headers["x-correlation-id"] = raw.correlationId;
  if (ctype?.startsWith("text/event-stream")) headers["x-accel-buffering"] = "no";
  return new Response(raw.body, { status: raw.status, headers });
}

export function createAskHandler<P = unknown>(opts: AskHandlerOptions<P>): AskHandler<P> {
  const base = (opts.basePath ?? "").replace(/\/+$/, "");
  const max = opts.maxBodyBytes ?? 16 * 1024;
  const allowed = new Set(opts.allowedOrigins ?? []);

  return async (request: Request, platform?: P): Promise<Response> => {
    const url = new URL(request.url);
    if (!url.pathname.startsWith(base)) return fail(404, "IF-REQUEST-UNKNOWN", "not found");
    const path = url.pathname.slice(base.length) || "/";
    const method = request.method.toUpperCase();
    try {
      if (method !== "GET" && method !== "POST") return fail(405, "IF-REQUEST-METHOD", "method not allowed");
      if (method === "POST") {
        const origin = request.headers.get("origin");
        if (origin !== null && origin !== url.origin && !allowed.has(origin)) {
          return fail(403, "IF-AUTH-ORIGIN", "cross-origin request refused");
        }
        const ctype = (request.headers.get("content-type") ?? "").split(";")[0]?.trim();
        if (ctype !== "application/json") {
          return fail(415, "IF-REQUEST-MEDIA", "content-type must be application/json");
        }
      }
      const user = await opts.getUser(request, platform as P);
      if (!user) return fail(401, "IF-AUTH-TOKEN-MISSING", "sign in to ask questions");
      const call = { user, ...(opts.timeoutMs !== undefined ? { timeoutMs: opts.timeoutMs } : {}) };
      const sc = opts.sidecar;

      if (method === "POST" && (path === "/ask" || path === "/ask/stream")) {
        const body = pick(await readBody(request, max), ASK_FIELDS);
        return forward(await sc.raw("POST", path === "/ask" ? "/v1/ask" : "/v1/ask/stream", call, body));
      }
      if (method === "GET" && path === "/suggestions") {
        const q = new URLSearchParams();
        const prefix = url.searchParams.get("prefix");
        const limit = url.searchParams.get("limit");
        if (prefix) q.set("prefix", prefix);
        if (limit) q.set("limit", limit);
        return forward(await sc.raw("GET", `/v1/suggestions${q.size ? `?${q}` : ""}`, call));
      }
      const m = /^\/answers\/([0-9a-f]{32})\/(how|feedback)$/.exec(path);
      if (m) {
        const [, rid, what] = m;
        if (what === "how" && method === "GET") return forward(await sc.raw("GET", `/v1/answers/${rid}/how`, call));
        if (what === "feedback" && method === "POST") {
          const body = pick(await readBody(request, max), FEEDBACK_FIELDS);
          return forward(await sc.raw("POST", `/v1/answers/${rid}/feedback`, call, body));
        }
      }
      return fail(404, "IF-REQUEST-UNKNOWN", "not found");
    } catch (err) {
      if (err instanceof InsightFlowError) {
        const status = err.status || (err.code === "IF-SDK-TIMEOUT" ? 504 : 502);
        return fail(status, err.code, err.message.replace(/^[A-Z0-9-]+: /, ""));
      }
      return fail(500, "IF-INTERNAL", "internal error");
    }
  };
}
