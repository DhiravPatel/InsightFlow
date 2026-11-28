/**
 * Adapter from a Fetch-API handler to a Node `http` / Express / Fastify-raw listener.
 *
 *   app.use("/insights", toNodeListener(handler));   // Express strips the mount path
 *
 * The listener passes `{ req, res }` as the handler's `platform` argument so `getUser` can
 * read the host session from the Node request (e.g. `req.session.user`).
 */
import type { IncomingMessage, ServerResponse } from "node:http";
import { Readable } from "node:stream";

import type { AskHandler } from "./proxy.js";

export interface NodePlatform {
  readonly req: IncomingMessage;
  readonly res: ServerResponse;
}

export function toNodeListener(
  handler: AskHandler<NodePlatform>,
): (req: IncomingMessage, res: ServerResponse) => Promise<void> {
  return async (req, res) => {
    const host = req.headers.host ?? "localhost";
    const proto = (req.socket as { encrypted?: boolean }).encrypted ? "https" : "http";
    const url = new URL(req.url ?? "/", `${proto}://${host}`);
    const headers = new Headers();
    for (const [k, v] of Object.entries(req.headers)) {
      if (v === undefined) continue;
      headers.set(k, Array.isArray(v) ? v.join(", ") : v);
    }
    const method = (req.method ?? "GET").toUpperCase();
    const init: RequestInit & { duplex?: "half" } = { method, headers };
    if (method !== "GET" && method !== "HEAD") {
      init.body = Readable.toWeb(req) as unknown as ReadableStream<Uint8Array>;
      init.duplex = "half";
    }
    const response = await handler(new Request(url, init), { req, res });
    res.statusCode = response.status;
    response.headers.forEach((value, key) => res.setHeader(key, value));
    if (!response.body) {
      res.end();
      return;
    }
    const reader = response.body.getReader();
    res.on("close", () => void reader.cancel().catch(() => undefined));
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!res.write(value)) await new Promise<void>((r) => res.once("drain", () => r()));
    }
    res.end();
  };
}
