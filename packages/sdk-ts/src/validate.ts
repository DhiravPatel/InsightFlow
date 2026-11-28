/**
 * Runtime validation of AskResponse against the generated JSON Schema (contract 2.0).
 *
 * A small evaluator for exactly the JSON Schema subset pydantic emits for the contract
 * (type, properties, required, additionalProperties, items, anyOf, enum, const, $ref into
 * $defs, minimum/maximum, minItems, maxLength). The test suite checks that it agrees with
 * Ajv (draft 2020-12) on every fixture and on mutated fixtures. Browser-safe.
 *
 * Versioning: "2.0" is validated strictly (unknown properties are errors). A later minor
 * version ("2.N") may only add fields, so unknown properties are then ignored. Any other
 * major version is rejected.
 */
import type { AskResponse } from "./contract.generated.js";
import { ContractError } from "./errors.js";
import { ASK_RESPONSE_SCHEMA } from "./schema.generated.js";

type Schema = { readonly [key: string]: unknown };

const DEFS = (ASK_RESPONSE_SCHEMA as unknown as { $defs: Record<string, Schema> }).$defs;
const MAX_PROBLEMS = 20;

function typeOk(type: string, v: unknown): boolean {
  switch (type) {
    case "object":
      return typeof v === "object" && v !== null && !Array.isArray(v);
    case "array":
      return Array.isArray(v);
    case "string":
      return typeof v === "string";
    case "integer":
      return typeof v === "number" && Number.isInteger(v);
    case "number":
      return typeof v === "number" && Number.isFinite(v);
    case "boolean":
      return typeof v === "boolean";
    case "null":
      return v === null;
    default:
      return false;
  }
}

function check(schema: Schema, v: unknown, path: string, out: string[], lenient: boolean): void {
  if (out.length >= MAX_PROBLEMS) return;
  const ref = schema["$ref"];
  if (typeof ref === "string") {
    const target = DEFS[ref.slice(ref.lastIndexOf("/") + 1)];
    if (!target) {
      out.push(`${path}: unresolvable $ref ${ref}`);
      return;
    }
    check(target, v, path, out, lenient);
    return;
  }
  const anyOf = schema["anyOf"];
  if (Array.isArray(anyOf)) {
    const ok = anyOf.some((s) => {
      const sub: string[] = [];
      check(s as Schema, v, path, sub, lenient);
      return sub.length === 0;
    });
    if (!ok) out.push(`${path}: matches none of the allowed shapes`);
    return;
  }
  if ("const" in schema && v !== schema["const"]) {
    out.push(`${path}: must be ${JSON.stringify(schema["const"])}`);
    return;
  }
  const en = schema["enum"];
  if (Array.isArray(en) && !en.includes(v as never)) {
    out.push(`${path}: ${JSON.stringify(v)} is not one of ${en.map((e) => JSON.stringify(e)).join(", ")}`);
    return;
  }
  const type = schema["type"];
  if (typeof type === "string" && !typeOk(type, v)) {
    out.push(`${path}: expected ${type}`);
    return;
  }
  if (typeof v === "number") {
    const min = schema["minimum"];
    const max = schema["maximum"];
    if (typeof min === "number" && v < min) out.push(`${path}: below minimum ${min}`);
    if (typeof max === "number" && v > max) out.push(`${path}: above maximum ${max}`);
  }
  if (typeof v === "string") {
    const maxLen = schema["maxLength"];
    // JSON Schema counts code points, not UTF-16 units.
    if (typeof maxLen === "number" && [...v].length > maxLen) out.push(`${path}: longer than ${maxLen}`);
  }
  if (Array.isArray(v)) {
    const minItems = schema["minItems"];
    if (typeof minItems === "number" && v.length < minItems) out.push(`${path}: fewer than ${minItems} items`);
    const items = schema["items"];
    if (items && typeof items === "object") {
      v.forEach((item, i) => check(items as Schema, item, `${path}[${i}]`, out, lenient));
    }
    return;
  }
  if (typeOk("object", v)) {
    const obj = v as Record<string, unknown>;
    const props = (schema["properties"] ?? {}) as Record<string, Schema>;
    const required = (schema["required"] ?? []) as string[];
    for (const key of required) {
      if (!(key in obj)) out.push(`${path}.${key}: missing`);
    }
    const extra = schema["additionalProperties"];
    for (const [key, value] of Object.entries(obj)) {
      const p = props[key];
      if (p) check(p, value, `${path}.${key}`, out, lenient);
      else if (extra === false) {
        if (!lenient) out.push(`${path}.${key}: unknown property`);
      } else if (extra && typeof extra === "object") check(extra as Schema, value, `${path}.${key}`, out, lenient);
    }
  }
}

/** Problems found in `value` (empty when it is a valid AskResponse). */
export function validateAskResponse(value: unknown): string[] {
  const out: string[] = [];
  const version = typeOk("object", value) ? (value as Record<string, unknown>)["contract_version"] : undefined;
  if (typeof version !== "string" || !/^2\.\d+$/.test(version)) {
    return [`$.contract_version: unsupported contract version ${JSON.stringify(version)} (this SDK speaks 2.x)`];
  }
  const lenient = version !== "2.0";
  const schema = lenient
    ? { ...(ASK_RESPONSE_SCHEMA as unknown as Schema), properties: { ...(ASK_RESPONSE_SCHEMA.properties as object), contract_version: { type: "string" } } }
    : (ASK_RESPONSE_SCHEMA as unknown as Schema);
  check(schema, value, "$", out, lenient);
  return out;
}

/** Return `value` typed as AskResponse, or throw ContractError listing what is wrong. */
export function parseAskResponse(value: unknown, correlationId?: string): AskResponse {
  const problems = validateAskResponse(value);
  if (problems.length) throw new ContractError(problems, correlationId);
  return value as AskResponse;
}
