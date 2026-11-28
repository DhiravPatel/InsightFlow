/**
 * Server-side client for the InsightFlow sidecar (Topology T2, XIII.3).
 *
 *   const sidecar = new InsightFlowSidecar({ baseUrl: "http://127.0.0.1:8765", secret });
 *   const answer = await sidecar.ask("net sales last month", { user });
 *
 * `user` is the host's own authenticated user; a fresh short-lived token is signed for every
 * call. Only loopback base URLs are accepted (the sidecar only listens on loopback). No call
 * is retried unless it is idempotent (GET) and failed before a response arrived.
 */
import type { AskResponse } from "./contract.generated.js";
import { InsightFlowError } from "./errors.js";
import { parseSSE } from "./sse.js";
import { secretBytes, signContextToken } from "./token.js";
import type { FeedbackInput, HowCalculated, StreamEvent, Suggestion, UserContextInput } from "./types.js";
import { parseAskResponse } from "./validate.js";

export interface SidecarOptions {
  /** e.g. "http://127.0.0.1:8765". Must be loopback. */
  readonly baseUrl: string;
  /** Shared HS256 secret (>= 32 bytes), the sidecar's IF_SIDECAR_SECRET. */
  readonly secret: string | Uint8Array;
  /** Per-call deadline in ms (default 30 000). */
  readonly timeoutMs?: number;
  /** Token lifetime in seconds (default 60; at most 900). */
  readonly tokenTtlSeconds?: number;
  /** Retries for idempotent calls that got no response (default 1). */
  readonly retries?: number;
  /** Injected fetch (tests, instrumentation). Defaults to the global fetch. */
  readonly fetch?: typeof fetch;
}

export interface CallOptions {
  readonly user: UserContextInput;
  readonly signal?: AbortSignal;
  readonly timeoutMs?: number;
  /** Propagated as X-Correlation-Id (letters, digits, `_.:-`, at most 128). */
  readonly correlationId?: string;
}

export interface AskOptions extends CallOptions {
  readonly conversationId?: string;
  readonly sourceId?: string;
}

const LOOPBACK = new Set(["127.0.0.1", "localhost", "[::1]", "::1"]);
const CORRELATION = /^[A-Za-z0-9_.:-]{1,128}$/;
const MAX_QUESTION_CHARS = 2000;

function isLoopback(host: string): boolean {
  return LOOPBACK.has(host) || /^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(host);
}

/** Raw sidecar call result for proxies that forward the body untouched. */
export interface RawResponse {
  readonly status: number;
  readonly headers: Headers;
  readonly body: ReadableStream<Uint8Array> | null;
  readonly correlationId: string | undefined;
}

export class InsightFlowSidecar {
  readonly baseUrl: string;
  readonly #secret: string | Uint8Array;
  readonly #timeoutMs: number;
  readonly #ttl: number;
  readonly #retries: number;
  readonly #fetch: typeof fetch;

  constructor(opts: SidecarOptions) {
    let url: URL;
    try {
      url = new URL(opts.baseUrl);
    } catch {
      throw new InsightFlowError("IF-SDK-CONFIG", "baseUrl is not a valid URL");
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      throw new InsightFlowError("IF-SDK-CONFIG", "baseUrl must be http(s)");
    }
    if (!isLoopback(url.hostname)) {
      throw new InsightFlowError(
        "IF-SDK-CONFIG",
        "baseUrl must be a loopback address: the sidecar is never reachable over the network",
      );
    }
    if (url.username || url.password || url.search || url.hash) {
      throw new InsightFlowError("IF-SDK-CONFIG", "baseUrl must not carry credentials, a query or a fragment");
    }
    this.baseUrl = url.origin + url.pathname.replace(/\/+$/, "");
    secretBytes(opts.secret); // fail at start-up, not on the first call
    this.#secret = opts.secret;
    this.#timeoutMs = opts.timeoutMs ?? 30_000;
    this.#ttl = opts.tokenTtlSeconds ?? 60;
    this.#retries = Math.max(0, opts.retries ?? 1);
    const f = opts.fetch ?? globalThis.fetch;
    if (typeof f !== "function") throw new InsightFlowError("IF-SDK-CONFIG", "no fetch implementation available");
    this.#fetch = f;
  }

  /** Answer a question for `user` (contract 2.0, validated). */
  async ask(question: string, opts: AskOptions): Promise<AskResponse> {
    const { json, correlationId } = await this.#json("POST", "/v1/ask", opts, askBody(question, opts));
    return parseAskResponse(json, correlationId);
  }

  /** IX.11 event stream; the last event is `done` (with the validated response) or `error`. */
  async *askStream(question: string, opts: AskOptions): AsyncGenerator<StreamEvent> {
    const raw = await this.raw("POST", "/v1/ask/stream", opts, askBody(question, opts));
    if (raw.status !== 200 || !raw.body) throw await errorFrom(raw);
    for await (const msg of parseSSE(raw.body)) {
      let data: Record<string, unknown>;
      try {
        data = JSON.parse(msg.data) as Record<string, unknown>;
      } catch {
        throw new InsightFlowError("IF-SDK-CONTRACT", "stream event is not JSON", 200, raw.correlationId);
      }
      if (msg.event === "done") {
        yield { event: "done", response: parseAskResponse(data["response"], raw.correlationId) };
        return;
      }
      yield { ...data, event: msg.event } as StreamEvent;
      if (msg.event === "error") return;
    }
    throw new InsightFlowError("IF-SDK-STREAM-ENDED", "stream ended without a done event", 200, raw.correlationId);
  }

  /** Routing explanation (analysts; executes nothing). */
  async explain(question: string, opts: CallOptions): Promise<Record<string, unknown>> {
    const { json } = await this.#json("POST", "/v1/explain", opts, askBody(question, opts));
    return json as Record<string, unknown>;
  }

  async suggestions(opts: CallOptions & { readonly prefix?: string; readonly limit?: number }): Promise<Suggestion[]> {
    const q = new URLSearchParams();
    if (opts.prefix) q.set("prefix", opts.prefix);
    if (opts.limit !== undefined) q.set("limit", String(opts.limit));
    const path = `/v1/suggestions${q.size ? `?${q}` : ""}`;
    const { json } = await this.#json("GET", path, opts);
    return (json as { suggestions: Suggestion[] }).suggestions;
  }

  async howCalculated(requestId: string, opts: CallOptions): Promise<HowCalculated> {
    const { json } = await this.#json("GET", `/v1/answers/${checkRequestId(requestId)}/how`, opts);
    return json as HowCalculated;
  }

  async feedback(requestId: string, input: FeedbackInput, opts: CallOptions): Promise<void> {
    const body: Record<string, unknown> = { rating: input.rating };
    if (input.reason !== undefined) body["reason"] = input.reason;
    if (input.comment !== undefined) body["comment"] = input.comment;
    await this.#json("POST", `/v1/answers/${checkRequestId(requestId)}/feedback`, opts, body);
  }

  async health(opts: { readonly signal?: AbortSignal; readonly timeoutMs?: number } = {}): Promise<{
    status: string;
    contract_version: string;
  }> {
    const raw = await this.raw("GET", "/v1/health", opts, undefined, false);
    const json = (await readJson(raw)) as { status: string; contract_version: string };
    return json;
  }

  /** Low-level call returning the unread body (used by the proxy handler). */
  async raw(
    method: "GET" | "POST",
    path: string,
    opts: Partial<CallOptions>,
    body?: unknown,
    auth = true,
  ): Promise<RawResponse> {
    const headers: Record<string, string> = { accept: method === "POST" && path.endsWith("/stream") ? "text/event-stream" : "application/json" };
    if (auth) {
      if (!opts.user) throw new InsightFlowError("IF-AUTH-TOKEN-MISSING", "a user context is required");
      headers["authorization"] = `Bearer ${signContextToken(opts.user, this.#secret, { ttlSeconds: this.#ttl })}`;
    }
    if (opts.correlationId !== undefined) {
      if (!CORRELATION.test(opts.correlationId)) throw new InsightFlowError("IF-REQUEST-INVALID", "correlationId is invalid");
      headers["x-correlation-id"] = opts.correlationId;
    }
    if (body !== undefined) headers["content-type"] = "application/json";
    const attempts = method === "GET" ? this.#retries + 1 : 1;
    for (let attempt = 1; ; attempt++) {
      const timeout = AbortSignal.timeout(opts.timeoutMs ?? this.#timeoutMs);
      const signal = opts.signal ? AbortSignal.any([opts.signal, timeout]) : timeout;
      try {
        const init: RequestInit = { method, headers, signal, redirect: "error" };
        if (body !== undefined) init.body = JSON.stringify(body);
        const res = await this.#fetch(this.baseUrl + path, init);
        return {
          status: res.status,
          headers: res.headers,
          body: res.body,
          correlationId: res.headers.get("x-correlation-id") ?? undefined,
        };
      } catch (err) {
        if (opts.signal?.aborted) throw new InsightFlowError("IF-SDK-ABORTED", "the call was cancelled");
        if (timeout.aborted) throw new InsightFlowError("IF-SDK-TIMEOUT", "the sidecar did not answer in time");
        if (attempt >= attempts) {
          throw new InsightFlowError("IF-SDK-UNAVAILABLE", `the sidecar is unreachable (${(err as Error).name})`);
        }
      }
    }
  }

  async #json(
    method: "GET" | "POST",
    path: string,
    opts: CallOptions,
    body?: unknown,
  ): Promise<{ json: unknown; correlationId: string | undefined }> {
    const raw = await this.raw(method, path, opts, body);
    if (raw.status < 200 || raw.status >= 300) throw await errorFrom(raw);
    return { json: await readJson(raw), correlationId: raw.correlationId };
  }
}

function askBody(question: string, opts: Partial<AskOptions>): Record<string, unknown> {
  if (typeof question !== "string" || !question.trim()) {
    throw new InsightFlowError("IF-REQUEST-INVALID", "question is required");
  }
  if ([...question].length > MAX_QUESTION_CHARS) {
    throw new InsightFlowError("IF-REQUEST-INVALID", `question is longer than ${MAX_QUESTION_CHARS} characters`);
  }
  const body: Record<string, unknown> = { question };
  if (opts.conversationId !== undefined) body["conversation_id"] = opts.conversationId;
  if (opts.sourceId !== undefined) body["source_id"] = opts.sourceId;
  return body;
}

function checkRequestId(id: string): string {
  if (!/^[0-9a-f]{32}$/.test(id)) throw new InsightFlowError("IF-REQUEST-UNKNOWN", "unknown request_id", 404);
  return id;
}

async function readJson(raw: RawResponse): Promise<unknown> {
  const text = raw.body ? await new Response(raw.body).text() : "";
  try {
    return JSON.parse(text);
  } catch {
    throw new InsightFlowError("IF-SDK-CONTRACT", "sidecar response is not JSON", raw.status, raw.correlationId);
  }
}

async function errorFrom(raw: RawResponse): Promise<InsightFlowError> {
  let code = `IF-SDK-HTTP-${raw.status}`;
  let message = `sidecar returned HTTP ${raw.status}`;
  try {
    const json = (await readJson(raw)) as { error?: { code?: unknown; message?: unknown } };
    if (typeof json.error?.code === "string") code = json.error.code;
    if (typeof json.error?.message === "string") message = json.error.message;
  } catch {
    /* keep the HTTP-derived code */
  }
  return new InsightFlowError(code, message, raw.status, raw.correlationId);
}
