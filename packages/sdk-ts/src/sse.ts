/** Minimal Server-Sent Events parser (WHATWG event-stream format) over a byte stream. */

export interface SSEMessage {
  readonly event: string;
  readonly data: string;
  readonly id?: string;
}

const MAX_EVENT_BYTES = 4 * 1024 * 1024;

/** Yield messages from `body`. Handles chunks split anywhere (including inside UTF-8
 * sequences and CRLF pairs), multi-line `data:`, comments and a missing final blank line. */
export async function* parseSSE(body: ReadableStream<Uint8Array>): AsyncGenerator<SSEMessage> {
  const decoder = new TextDecoder("utf-8");
  const reader = body.getReader();
  let buf = "";
  let carry = ""; // a trailing CR may be the first half of a CRLF split across chunks
  try {
    for (;;) {
      const { done, value } = await reader.read();
      let text = carry + (done ? decoder.decode() : decoder.decode(value, { stream: true }));
      carry = "";
      if (!done && text.endsWith("\r")) {
        carry = "\r";
        text = text.slice(0, -1);
      }
      buf += text.replace(/\r\n?/g, "\n");
      let cut: number;
      while ((cut = buf.indexOf("\n\n")) !== -1) {
        const block = buf.slice(0, cut);
        buf = buf.slice(cut + 2);
        const msg = parseBlock(block);
        if (msg) yield msg;
      }
      if (buf.length > MAX_EVENT_BYTES) throw new Error("event-stream message too large");
      if (done) {
        const msg = parseBlock(buf);
        if (msg) yield msg;
        return;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

function parseBlock(block: string): SSEMessage | null {
  let event = "message";
  let id: string | undefined;
  const data: string[] = [];
  let any = false;
  for (const line of block.split("\n")) {
    if (line === "" || line.startsWith(":")) continue;
    const i = line.indexOf(":");
    const field = i === -1 ? line : line.slice(0, i);
    let value = i === -1 ? "" : line.slice(i + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") event = value;
    else if (field === "data") {
      data.push(value);
      any = true;
    } else if (field === "id") id = value;
  }
  if (!any) return null;
  return id === undefined ? { event, data: data.join("\n") } : { event, data: data.join("\n"), id };
}
