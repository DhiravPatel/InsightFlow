import assert from "node:assert/strict";
import { test } from "node:test";

import { parseSSE, type SSEMessage } from "../src/sse.js";

function streamOf(chunks: Uint8Array[]): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(c) {
      for (const ch of chunks) c.enqueue(ch);
      c.close();
    },
  });
}

async function collect(chunks: Uint8Array[]): Promise<SSEMessage[]> {
  const out: SSEMessage[] = [];
  for await (const m of parseSSE(streamOf(chunks))) out.push(m);
  return out;
}

const TEXT =
  ": comment\n" +
  'event: accepted\ndata: {}\n\n' +
  'event: narrative_delta\ndata: {"text":"Net sales ₹26,465.37 — नमस्ते."}\n\n' +
  "data: line one\ndata: line two\nid: 7\n\n" +
  'event: done\r\ndata: {"ok":true}\r\n\r\n' +
  "event: trailing\ndata: no final blank line";

const EXPECTED: SSEMessage[] = [
  { event: "accepted", data: "{}" },
  { event: "narrative_delta", data: '{"text":"Net sales ₹26,465.37 — नमस्ते."}' },
  { event: "message", data: "line one\nline two", id: "7" },
  { event: "done", data: '{"ok":true}' },
  { event: "trailing", data: "no final blank line" },
];

test("parses a whole stream", async () => {
  assert.deepEqual(await collect([new TextEncoder().encode(TEXT)]), EXPECTED);
});

test("parses identically when split at every byte boundary", async () => {
  const bytes = new TextEncoder().encode(TEXT);
  for (let i = 1; i < bytes.length; i++) {
    const got = await collect([bytes.slice(0, i), bytes.slice(i)]);
    assert.deepEqual(got, EXPECTED, `split at ${i}`);
  }
});

test("parses one byte at a time", async () => {
  const bytes = new TextEncoder().encode(TEXT);
  assert.deepEqual(await collect([...bytes].map((b) => new Uint8Array([b]))), EXPECTED);
});

test("blocks without data are ignored", async () => {
  assert.deepEqual(await collect([new TextEncoder().encode("event: x\n\n: only a comment\n\n")]), []);
});
