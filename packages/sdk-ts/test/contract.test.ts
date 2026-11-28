import assert from "node:assert/strict";
import { test } from "node:test";

import Ajv2020Module from "ajv/dist/2020.js";

import { ASK_RESPONSE_SCHEMA, ContractError, parseAskResponse, validateAskResponse } from "../src/contract.js";
import { fixture, responseFixtures } from "./helpers.js";

const Ajv2020 = (Ajv2020Module as any).default ?? Ajv2020Module;
const ajv = new Ajv2020({ strict: false, allErrors: true });
const ajvValidate = ajv.compile(ASK_RESPONSE_SCHEMA as object);

const FIXTURES = responseFixtures();

test("there is a fixture for every route family the UI renders", () => {
  const routes = new Set(FIXTURES.map(([, d]) => d.response.route));
  for (const r of ["semantic", "rag", "agentic", "clarify", "deny", "abstain"]) assert.ok(routes.has(r), r);
});

for (const [name, doc] of FIXTURES) {
  test(`fixture ${name} is a valid contract 2.0 response (SDK and Ajv agree)`, () => {
    assert.equal(ajvValidate(doc.response), true, JSON.stringify(ajvValidate.errors));
    assert.deepEqual(validateAskResponse(doc.response), []);
    assert.equal(parseAskResponse(doc.response).request_id, doc.response.request_id);
  });
}

test("stream fixture ends with a valid done response", () => {
  const events = fixture("stream").events;
  assert.equal(events[0].event, "accepted");
  assert.equal(events.at(-1).event, "done");
  assert.deepEqual(validateAskResponse(events.at(-1).response), []);
});

type Mutation = [string, (d: any) => void];
const MUTATIONS: Mutation[] = [
  ["missing request_id", (d) => delete d.request_id],
  ["status not in enum", (d) => (d.status = "ok")],
  ["route not in enum", (d) => (d.route = "llm")],
  ["confidence above 1", (d) => d.confidence && (d.confidence.score = 1.5)],
  ["kpis not an array", (d) => (d.kpis = {})],
  ["unknown top-level field", (d) => (d.extra = 1)],
  ["unknown nested field", (d) => (d.provenance.secret = "x")],
  ["narrative.short too long", (d) => (d.narrative = { short: "x".repeat(281), full: "" })],
  ["certified as string", (d) => (d.certified = "true")],
  ["data rows not arrays", (d) => (d.data = { columns: [], rows: [1], row_count: 1, truncated: false })],
  ["cost.queries fractional", (d) => (d.cost.queries = 1.5)],
  ["clarification with no options", (d) => (d.clarification = { slot: "metric", reason: "", options: [] })],
  ["provenance null", (d) => (d.provenance = null)],
  ["level not in enum", (d) => (d.level = "L9")],
];

for (const [name, doc] of FIXTURES) {
  for (const [what, mutate] of MUTATIONS) {
    test(`${name}: ${what} is rejected by both validators`, () => {
      const d = structuredClone(doc.response);
      mutate(d);
      if (JSON.stringify(d) === JSON.stringify(doc.response)) return; // mutation did not apply
      assert.equal(ajvValidate(d), false, "ajv accepted");
      assert.notDeepEqual(validateAskResponse(d), [], "sdk accepted");
      assert.throws(() => parseAskResponse(d), ContractError);
    });
  }
}

test("contract versions: 2.0 strict, 2.N lenient on additions, others rejected", () => {
  const d = structuredClone(fixture("kpi_scalar").response);
  d.new_field = { anything: true };
  assert.notDeepEqual(validateAskResponse(d), []);
  d.contract_version = "2.1";
  assert.deepEqual(validateAskResponse(d), []);
  d.status = "bogus";
  assert.notDeepEqual(validateAskResponse(d), []);
  for (const v of ["3.0", "1.9", 2, null, undefined]) {
    const e = structuredClone(fixture("kpi_scalar").response);
    e.contract_version = v;
    assert.match(validateAskResponse(e)[0] ?? "", /unsupported contract version/);
  }
  assert.match(validateAskResponse("nope")[0] ?? "", /unsupported/);
});
