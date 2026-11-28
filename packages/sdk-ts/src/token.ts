/**
 * Signed context tokens for the sidecar (ADR-048): compact JWS, HS256 only, short-lived.
 * Server-side only: the secret must never reach a browser. The sidecar verifies with
 * `insightflow.integrations.tokens.verify_context_token` (same claim names).
 */
import { createHmac } from "node:crypto";

import { InsightFlowError } from "./errors.js";
import type { UserContextInput } from "./types.js";

export const AUDIENCE = "insightflow-sidecar";
export const MIN_SECRET_BYTES = 32;
/** The sidecar rejects tokens living longer than 15 minutes. */
export const MAX_TTL_SECONDS = 900;

const ID = /^[A-Za-z0-9_.:@-]{1,128}$/;
const ROLE = /^[A-Za-z0-9_.:-]{1,64}$/;
const ATTR = /^[a-z][a-z0-9_]{0,63}$/;

export interface SignOptions {
  readonly ttlSeconds?: number;
  readonly audience?: string;
  /** Milliseconds since the epoch (tests). */
  readonly now?: number;
  readonly kid?: string;
}

function b64url(buf: Buffer): string {
  return buf.toString("base64url");
}

export function secretBytes(secret: string | Uint8Array): Buffer {
  const b = typeof secret === "string" ? Buffer.from(secret, "utf8") : Buffer.from(secret);
  if (b.length < MIN_SECRET_BYTES) {
    throw new InsightFlowError("IF-AUTH-WEAK-SECRET", `sidecar secret must be at least ${MIN_SECRET_BYTES} bytes`);
  }
  return b;
}

/** Fail fast on identities the sidecar would reject (same rules as Python UserContext). */
export function checkUser(user: UserContextInput): void {
  const bad = (what: string): never => {
    throw new InsightFlowError("IF-AUTH-TOKEN-CLAIMS", `invalid ${what} in user context`);
  };
  if (!ID.test(user.tenantId)) bad("tenantId");
  if (!ID.test(user.userId)) bad("userId");
  for (const r of user.roles ?? []) if (!ROLE.test(r)) bad("role");
  for (const u of user.orgUnitIds ?? []) if (!ROLE.test(u)) bad("orgUnitId");
  if (user.persona !== undefined && !ROLE.test(user.persona)) bad("persona");
  for (const [k, v] of Object.entries(user.attributes ?? {})) {
    if (!ATTR.test(k)) bad("attribute name");
    if (!["string", "number", "boolean"].includes(typeof v)) bad("attribute value");
    if (typeof v === "number" && !Number.isInteger(v)) bad("attribute value (integers only)");
  }
}

export function signContextToken(user: UserContextInput, secret: string | Uint8Array, opts: SignOptions = {}): string {
  const key = secretBytes(secret);
  checkUser(user);
  const ttl = opts.ttlSeconds ?? 300;
  if (!Number.isInteger(ttl) || ttl < 1 || ttl > MAX_TTL_SECONDS) {
    throw new InsightFlowError("IF-AUTH-TOKEN-TTL", `ttlSeconds must be 1..${MAX_TTL_SECONDS}`);
  }
  const iat = Math.floor((opts.now ?? Date.now()) / 1000);
  const claims: Record<string, unknown> = {
    sub: user.userId,
    tenant_id: user.tenantId,
    roles: [...(user.roles ?? [])],
    org_unit_ids: [...(user.orgUnitIds ?? [])],
    attributes: { ...(user.attributes ?? {}) },
    locale: user.locale ?? "en-IN",
    timezone: user.timezone ?? "UTC",
    can_view_sql: user.canViewSql === true,
    iat,
    exp: iat + ttl,
    aud: opts.audience ?? AUDIENCE,
  };
  if (user.persona !== undefined) claims["persona"] = user.persona;
  if (user.grantsValidUntil !== undefined) claims["grants_valid_until"] = Math.floor(user.grantsValidUntil.getTime() / 1000);
  const header: Record<string, string> = { alg: "HS256", typ: "JWT" };
  if (opts.kid !== undefined) header["kid"] = opts.kid;
  const signing = `${b64url(Buffer.from(JSON.stringify(header)))}.${b64url(Buffer.from(JSON.stringify(claims)))}`;
  const sig = createHmac("sha256", key).update(signing).digest();
  return `${signing}.${b64url(sig)}`;
}
