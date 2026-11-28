/**
 * Browser transport to the *host's* endpoint (never to the sidecar): the host mounts
 * `createAskHandler` from `@insightflow/sdk` (Node) or the Python adapters under e.g.
 * "/insights", authenticates the user from its own session cookie, and forwards.
 * Responses are validated against contract 2.x before the UI renders anything.
 */
import {
  type AskResponse,
  type FeedbackInput,
  type HowCalculated,
  InsightFlowError,
  parseAskResponse,
  parseSSE,
  type StreamEvent,
  type Suggestion,
} from "@insightflow/sdk/contract";

export interface AskInput {
  readonly question: string;
  readonly conversationId?: string;
  readonly signal?: AbortSignal;
}

/** A downloaded export (SEC2-10): watermarked by the server, never built in the browser. */
export interface ExportFile {
  readonly blob: Blob;
  readonly filename: string;
}

/** Hosts with their own API shape implement this instead of using `endpoint`. */
export interface Transport {
  ask(input: AskInput): Promise<AskResponse>;
  askStream?(input: AskInput): AsyncIterable<StreamEvent>;
  suggestions(prefix: string, signal?: AbortSignal): Promise<readonly Suggestion[]>;
  howCalculated(requestId: string): Promise<HowCalculated | null>;
  feedback(requestId: string, input: FeedbackInput): Promise<void>;
  /** Optional: offered only when the answer carries an `export` action. */
  exportData?(requestId: string, format: "csv" | "json"): Promise<ExportFile>;
}

async function errorOf(res: Response): Promise<InsightFlowError> {
  let code = `IF-UI-HTTP-${res.status}`;
  let message = `HTTP ${res.status}`;
  try {
    const body = (await res.json()) as { error?: { code?: string; message?: string } };
    if (typeof body.error?.code === "string") code = body.error.code;
    if (typeof body.error?.message === "string") message = body.error.message;
  } catch {
    /* keep HTTP code */
  }
  return new InsightFlowError(code, message, res.status, res.headers.get("x-correlation-id") ?? undefined);
}

export function httpTransport(endpoint: string, fetchImpl: typeof fetch = fetch.bind(globalThis)): Transport {
  const base = endpoint.replace(/\/+$/, "");
  const post = (path: string, body: unknown, signal?: AbortSignal, accept = "application/json") => {
    const init: RequestInit = {
      method: "POST",
      credentials: "same-origin",
      headers: { "content-type": "application/json", accept },
      body: JSON.stringify(body),
    };
    if (signal) init.signal = signal;
    return fetchImpl(`${base}${path}`, init);
  };
  const askBody = (i: AskInput) => (i.conversationId ? { question: i.question, conversation_id: i.conversationId } : { question: i.question });

  return {
    async ask(input) {
      const res = await post("/ask", askBody(input), input.signal);
      if (!res.ok) throw await errorOf(res);
      return parseAskResponse(await res.json(), res.headers.get("x-correlation-id") ?? undefined);
    },
    async *askStream(input) {
      const res = await post("/ask/stream", askBody(input), input.signal, "text/event-stream");
      if (!res.ok || !res.body) throw await errorOf(res);
      for await (const msg of parseSSE(res.body)) {
        const data = JSON.parse(msg.data) as Record<string, unknown>;
        if (msg.event === "done") {
          yield { event: "done", response: parseAskResponse(data["response"]) };
          return;
        }
        yield { ...data, event: msg.event } as StreamEvent;
        if (msg.event === "error") return;
      }
      throw new InsightFlowError("IF-SDK-STREAM-ENDED", "stream ended without a done event");
    },
    async suggestions(prefix, signal) {
      const q = prefix ? `?prefix=${encodeURIComponent(prefix)}&limit=8` : "?limit=8";
      const init: RequestInit = { credentials: "same-origin", headers: { accept: "application/json" } };
      if (signal) init.signal = signal;
      const res = await fetchImpl(`${base}/suggestions${q}`, init);
      if (!res.ok) throw await errorOf(res);
      const body = (await res.json()) as { suggestions?: Suggestion[] };
      return Array.isArray(body.suggestions) ? body.suggestions : [];
    },
    async howCalculated(requestId) {
      const res = await fetchImpl(`${base}/answers/${encodeURIComponent(requestId)}/how`, {
        credentials: "same-origin",
        headers: { accept: "application/json" },
      });
      if (res.status === 404) return null;
      if (!res.ok) throw await errorOf(res);
      return (await res.json()) as HowCalculated;
    },
    async feedback(requestId, input) {
      const res = await post(`/answers/${encodeURIComponent(requestId)}/feedback`, input);
      if (!res.ok) throw await errorOf(res);
    },
    async exportData(requestId, format) {
      const res = await fetchImpl(`${base}/answers/${encodeURIComponent(requestId)}/export?format=${format}`, {
        credentials: "same-origin",
        headers: { accept: format === "csv" ? "text/csv" : "application/json" },
      });
      if (!res.ok) throw await errorOf(res);
      const cd = res.headers.get("content-disposition") ?? "";
      const name = /filename="([^"]+)"/.exec(cd)?.[1] ?? `insightflow-export.${format}`;
      return { blob: await res.blob(), filename: name.replace(/[^A-Za-z0-9._-]/g, "_") };
    },
  };
}
