/**
 * Driven by tests/integration/sidecar/test_sdk_ts.py: reads a plan on stdin, calls a *real*
 * Python sidecar through the SDK (token signed here in TypeScript, verified there in Python)
 * and prints what it got as one JSON document on stdout.
 */
import { InsightFlowSidecar } from "../../src/client.js";
import { InsightFlowError } from "../../src/errors.js";
import type { UserContextInput } from "../../src/types.js";

interface Plan {
  base: string;
  secret: string;
  cases: Array<{ user: UserContextInput; question: string; conversationId?: string }>;
  stream: { user: UserContextInput; question: string };
  suggestions: { user: UserContextInput; prefix: string };
  foreign: UserContextInput;
}

async function main(): Promise<void> {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  const plan = JSON.parse(input) as Plan;
  const sc = new InsightFlowSidecar({ baseUrl: plan.base, secret: plan.secret, timeoutMs: 60_000 });
  const answers = [];
  for (const c of plan.cases) {
    const opts = c.conversationId ? { user: c.user, conversationId: c.conversationId } : { user: c.user };
    answers.push(await sc.ask(c.question, opts));
  }
  const events = [];
  for await (const e of sc.askStream(plan.stream.question, { user: plan.stream.user })) events.push(e);
  const suggestions = await sc.suggestions({ user: plan.suggestions.user, prefix: plan.suggestions.prefix, limit: 5 });
  const first = answers[0]!;
  const how = await sc.howCalculated(first.request_id, { user: plan.cases[0]!.user });
  let foreignHow = "none";
  try {
    await sc.howCalculated(first.request_id, { user: plan.foreign });
  } catch (e) {
    foreignHow = (e as InsightFlowError).code;
  }
  await sc.feedback(first.request_id, { rating: "up", reason: "other", comment: "from node" }, { user: plan.cases[0]!.user });
  const health = await sc.health();
  process.stdout.write(JSON.stringify({ answers, events, suggestions, how, foreignHow, health }));
}

main().catch((e: unknown) => {
  process.stderr.write(String((e as Error).stack ?? e));
  process.exit(1);
});
