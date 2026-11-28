import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { test } from "node:test";

import { InsightFlowError } from "../src/errors.js";
import { signContextToken } from "../src/token.js";
import { decodeToken, SECRET } from "./helpers.js";

const USER = {
  tenantId: "acme",
  userId: "mgr.south",
  roles: ["area_manager"],
  orgUnitIds: ["south"],
  attributes: { region: "south", level: 3, pilot: true },
  timezone: "Asia/Kolkata",
  locale: "hi-IN",
  persona: "manager",
  grantsValidUntil: new Date("2027-01-01T00:00:00Z"),
};

test("HS256 compact JWS with the sidecar's claim names", () => {
  const token = signContextToken(USER, SECRET, { now: 1_800_000_000_000, ttlSeconds: 120 });
  const [h, p, s] = token.split(".");
  const expected = createHmac("sha256", SECRET).update(`${h}.${p}`).digest("base64url");
  assert.equal(s, expected);
  const { header, claims } = decodeToken(token);
  assert.deepEqual(header, { alg: "HS256", typ: "JWT" });
  assert.deepEqual(claims, {
    sub: "mgr.south",
    tenant_id: "acme",
    roles: ["area_manager"],
    org_unit_ids: ["south"],
    attributes: { region: "south", level: 3, pilot: true },
    locale: "hi-IN",
    timezone: "Asia/Kolkata",
    can_view_sql: false,
    iat: 1_800_000_000,
    exp: 1_800_000_120,
    aud: "insightflow-sidecar",
    persona: "manager",
    grants_valid_until: 1_798_761_600,
  });
});

test("can_view_sql only when literally true", () => {
  assert.equal(decodeToken(signContextToken({ ...USER, canViewSql: true }, SECRET)).claims.can_view_sql, true);
  assert.equal(decodeToken(signContextToken({ ...USER, canViewSql: "yes" as never }, SECRET)).claims.can_view_sql, false);
});

test("weak secrets, long lifetimes and bad identities are refused before signing", () => {
  const code = (fn: () => unknown): string => {
    try {
      fn();
    } catch (e) {
      return (e as InsightFlowError).code;
    }
    return "none";
  };
  assert.equal(code(() => signContextToken(USER, "short")), "IF-AUTH-WEAK-SECRET");
  assert.equal(code(() => signContextToken(USER, SECRET, { ttlSeconds: 901 })), "IF-AUTH-TOKEN-TTL");
  assert.equal(code(() => signContextToken(USER, SECRET, { ttlSeconds: 0 })), "IF-AUTH-TOKEN-TTL");
  assert.equal(code(() => signContextToken({ ...USER, userId: "has space" }, SECRET)), "IF-AUTH-TOKEN-CLAIMS");
  assert.equal(code(() => signContextToken({ ...USER, roles: ["ok", "bad role"] }, SECRET)), "IF-AUTH-TOKEN-CLAIMS");
  assert.equal(code(() => signContextToken({ ...USER, attributes: { Bad: "x" } }, SECRET)), "IF-AUTH-TOKEN-CLAIMS");
  assert.equal(code(() => signContextToken({ ...USER, attributes: { ok: 1.5 } }, SECRET)), "IF-AUTH-TOKEN-CLAIMS");
});
