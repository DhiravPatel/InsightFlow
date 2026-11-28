/**
 * Test-only host app for the adapter matrix (tests/integration/adapters): the Node
 * `createAskHandler` in front of a *real* Python sidecar. The "session" is a test header,
 * `x-test-session`, mapped to users given on stdin; a real host reads its own session cookie.
 * Prints the listening port on stdout, then serves until stdin closes.
 */
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";

import { InsightFlowSidecar } from "../../src/client.js";
import { toNodeListener, type NodePlatform } from "../../src/node.js";
import { createAskHandler } from "../../src/proxy.js";
import type { UserContextInput } from "../../src/types.js";

interface Plan {
  sidecar: string;
  secret: string;
  users: Record<string, UserContextInput>;
}

async function main(): Promise<void> {
  const first = await new Promise<string>((resolve) => {
    let buf = "";
    process.stdin.on("data", (c) => {
      buf += c;
      const nl = buf.indexOf("\n");
      if (nl !== -1) resolve(buf.slice(0, nl));
    });
  });
  const plan = JSON.parse(first) as Plan;
  const sidecar = new InsightFlowSidecar({ baseUrl: plan.sidecar, secret: plan.secret, timeoutMs: 60_000 });
  const handler = createAskHandler<NodePlatform>({
    sidecar,
    basePath: "/insights",
    getUser: (_req, { req }) => {
      const key = req.headers["x-test-session"];
      return typeof key === "string" ? (plan.users[key] ?? null) : null;
    },
  });
  const server = createServer(toNodeListener(handler));
  await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
  process.stdout.write(`${(server.address() as AddressInfo).port}\n`);
  process.stdin.on("end", () => {
    server.closeAllConnections();
    server.close(() => process.exit(0));
  });
}

main().catch((e: unknown) => {
  process.stderr.write(String((e as Error).stack ?? e));
  process.exit(1);
});
