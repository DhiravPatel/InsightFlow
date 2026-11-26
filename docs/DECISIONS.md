# Architecture Decision Records

Format: each ADR has **Status**, **Context**, **Decision**, **Consequences** and **Satisfies**
(spec IDs). Status values: `accepted` (frozen; changing it needs a new ADR), `proposed`
(needs human sign-off). Phase 0 freezes ADR-001…008 as Part V Phase 0 requires ("Freeze ADRs
for package layout, identity contract, canonical IR, semantic model, and persistence").

Where v1 and v2 conflict, v2 wins (Part XXII). Spec references use the spec's own IDs.

| ADR | Title | Status |
|---|---|---|
| 001 | Package layout and dependency direction | accepted |
| 002 | UserContext and identity contract | accepted |
| 003 | Canonical IR v2 schema | accepted |
| 004 | Semantic model YAML schema | accepted |
| 005 | Metadata store schema (SQLite) | accepted |
| 006 | Response contract v2 | accepted |
| 007 | Zero-cost configuration profile and guard | accepted |
| 008 | Connector contract | accepted |
| 009 | Licence policy and licence checker | accepted (two entries need sign-off) |
| 010 | Network-denial mechanism | accepted |
| 011 | Toolchain and Python version | accepted |
| 012 | Traceability statuses and test layout | accepted |

---

## ADR-001 — Package layout and dependency direction

**Status:** accepted

**Context.** CLAUDE.md fixes the directory layout. The spec requires one entry point per
surface (U-01), engines that share one IR, policy engine, evidence model and chart compiler
(IX.1, U-02…U-05), and a library-first, embedded runtime (§2, T1).

**Decision.**
- Single Python distribution `insightflow` with a `src/` layout and the subpackages listed in
  CLAUDE.md (`api`, `config`, `context`, `catalog`, `semantic`, `normalize`, `understand`,
  `router`, `ir`, `vql`, `valueindex`, `policy`, `compile`, `execute`, `verify`, `evidence`,
  `claims`, `confidence`, `charts`, `narrative`, `rag`, `agent`, `models`, `cache`, `audit`,
  `obs`, `packs`, `eval`, `cli`, `integrations`). The top-level `insightflow/errors.py` holds
  the typed error base (`code = "IF-<AREA>-<NAME>"`).
- Zero-cost compliance (licence checker, attestation) lives in `config/` beside the guard; the
  CLAUDE.md layout has no separate compliance package and §115 is configuration-adjacent.
- **Dependency direction** (lower layers never import higher ones):
  1. `errors`, `config`, `context`, `obs`
  2. `catalog`, `semantic`, `ir`
  3. `policy`, `valueindex`, `normalize`, `understand`, `vql`
  4. `compile`, `execute`, `cache`, `audit`
  5. `verify`, `evidence`, `claims`, `confidence`
  6. engines: `router`, `rag`, `agent`, `models`
  7. presentation: `charts`, `narrative`
  8. surfaces: `api`, `cli`, `integrations`, `eval`, `packs`

  Engines talk to each other only through IR nodes and evidence objects, never by direct
  imports. A test that parses imports and enforces this table lands in M1 (no extra dependency).
- Public Python API (stable after Phase 2): `insightflow.InsightFlow`, `UserContext`,
  `AskResponse`, and the error classes.
- TypeScript lives in a pnpm workspace: `packages/sdk-ts` (`@insightflow/sdk`) and
  `packages/ui` (`@insightflow/ui`).

**Consequences.** Optional heavy libraries (onnxruntime, llama-cpp-python, pdfplumber, fastapi,
statsmodels) are imported lazily inside the subpackage that needs them, so `import insightflow`
works with only the core dependencies.

**Satisfies:** IF-SYS-002, IF-SYS-003, IF-SYS-005, U-01, U-02, U-03, ZC-03.

---

## ADR-002 — UserContext and identity contract

**Status:** accepted

**Context.** Identity must come from the host, never from prompt text (§3 steps 2–5, SEC2-03,
P-01). Missing identity must deny (§3 step 4). Personas shape defaults but never widen access
(P-00). Org-hierarchy scope and time-bound grants are part of the policy (OH-01, OH-06).

**Decision.** `insightflow.context.UserContext` is an immutable pydantic model (frozen, extra
keys forbidden) built **only by host code**:

| Field | Type | Rule |
|---|---|---|
| `tenant_id` | str (1–128, `[A-Za-z0-9_.:-]`) | required; empty → `IF-AUTH-MISSING-CONTEXT` → status `denied` |
| `user_id` | str (same shape) | required |
| `roles` | tuple[str, ...] | host roles; mapped to personas by config table (P-01, IF-SYS-108-V01) |
| `org_unit_ids` | tuple[str, ...] | optional; otherwise resolved from the membership source (§109) |
| `persona` | str \| None | *requested* persona; honoured only if granted (P-02, IF-SYS-108-V04) |
| `attributes` | Mapping[str, str \| int \| bool] | trusted claims for RLS predicates (e.g. `legal_entity`) |
| `grants_valid_until` | datetime \| None | time-bound access; expired → fail closed (OH-06) |
| `locale` | str (BCP 47), default `en-IN` | normalizer/number formatting |
| `timezone` | IANA name, default `UTC` | relative-date resolution (ACC-M12) |
| `can_view_sql` | bool, default False | gates `response.sql` (SEC2-09) |
| `auth_source` | `embedded` \| `jwt` \| `mcp_local` | recorded in audit |

- The runtime allocates `request_id`, `trace_id` and `query_id`s; the host cannot set them.
- Nothing in the question text, documents, DB values or model output can create or change a
  `UserContext` (SEC2-01, SEC2-02, SEC2-03). Phrases like "as the CEO" are ordinary text.
- **Persona resolution:** roles → candidate personas via the config mapping; unknown roles →
  `frontline` with narrowest scope (IF-SYS-108-V01); several personas → narrowest scope
  unless a granted persona was requested (P-02).
- **Policy fingerprint** = SHA-256 over (policy version, hierarchy snapshot version, tenant,
  sorted roles, resolved org scope, sorted attributes). It is part of every cache key
  (IF-SYS-112-V01, SEC2-07, OH-03).
- **Sidecar (T2):** the host sends a signed token (JWT, HS256 or EdDSA with a host-held key,
  verified with PyJWT, MIT, in the `[server]` extra). Claims map 1:1 onto the fields above.
  Unsigned or expired tokens → `denied`. **MCP:** identity comes from local config (SEC2-13).

**Consequences.** Every IR node, tool call and retrieval carries the same `UserContext`; the
agent re-authorizes each tool call with it (IF-SYS-104-V03).

**Satisfies:** v1 §3 (steps 2–5), IF-SYS-065, IF-SYS-068, IF-SYS-069, P-00, P-01, P-02,
OH-01, OH-03, OH-06, SEC2-03, SEC2-07, SEC2-09, SEC2-13, RT-05, IF-SYS-108-V01,
IF-SYS-108-V04, IF-SYS-104-V03.

---

## ADR-003 — Canonical IR v2 schema

**Status:** accepted (changes after Phase 2 require human approval per CLAUDE.md)

**Context.** All engines share one plan language (U-03). IX.6 lists ten node types. IR must be
versioned and hashable (IR-V2-01), a bounded DAG (IR-V2-02), carry `certified=false` for
table queries (IR-V2-03), and contain no SQL text (IR-V2-04). Models may only emit IR JSON
validated against a closed schema (ACC-M05, U-07).

**Decision.**

*Document envelope*

```json
{"ir_version": "2.0", "root": "n1", "nodes": {"n1": {"node": "MetricQuery", "...": "..."}}}
```

- `nodes` is a map of node id (`^n[0-9]{1,3}$`) → node; references between nodes are node ids
  (`IRRef`). `root` names the output node.
- Validation: every `IRRef` resolves; graph is acyclic; depth ≤ 6 and nodes ≤ 24 (limits may be
  lowered by config, never raised, under `zero_cost`).
- **Hash:** SHA-256 over canonical JSON (sorted keys, no whitespace, decimals as strings, node
  ids renumbered in topological order so equivalent plans hash equal). The hash is a cache-key
  component (IR-V2-01, IF-SYS-112-V01).
- Pydantic v2 discriminated union on `node`, `extra="forbid"` everywhere. The exported JSON
  Schema has `additionalProperties: false`; at request time the metric/dimension/column `enum`s
  are filled with the IDs the principal may see (ACC-M05, RT-05).

*Shared value types*

- `FieldRef`: `{"kind": "dimension"|"metric"|"column", "id": "<semantic or catalog id>"}`;
  IDs match `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)?$`. No expressions.
- `Filter`: `{"field": FieldRef, "op": eq|ne|in|not_in|gt|gte|lt|lte|between|is_null|not_null|starts_with, "values": [Literal...]}`.
  `Literal` is a typed scalar `{"type": string|integer|decimal|boolean|date|timestamp, "value": ...}`;
  values are always bound as parameters by the compiler.
- `TimeSpec`: `{"range": {"kind": "relative"|"absolute", "start", "end", "phrase"}, "grain": none|hour|day|week|month|quarter|year, "calendar": "<calendar id>"}`.
- `OrderBy`: `{"field": FieldRef, "dir": "asc"|"desc"}`; ties resolved by declared secondary
  key then entity id (ACC-M21).

*Node types (all of IX.6)*

| Node | Fields |
|---|---|
| `MetricQuery` | `metrics: [metric id]` (1–8), `dimensions: [dimension id]` (0–4), `filters: [Filter]`, `time: TimeSpec?`, `order: [OrderBy]`, `limit: int (1–10000)?`, `compare: IRRef?` |
| `TableQuery` | `tables: [table id]` (1–12), `join_path_id: str?`, `projections: [FieldRef]` (≤ 60 columns total), `aggregations: [{fn: count\|count_distinct\|sum\|avg\|min\|max\|median\|percentile, field: FieldRef?, p: float?}]`, `filters`, `order`, `limit`, `certified: Literal[false]` |
| `Compare` | `base: IRRef`, `other: IRRef`, `mode: abs\|pct\|share_point`, `align_by: {period: bool, dimension: id?}` |
| `Decompose` | `metric: id`, `period_a: TimeSpec`, `period_b: TimeSpec`, `candidate_dims: [id]` (1–6), `method: additive\|mix_rate\|ratio_chain`, `top_k: int (1–20)` |
| `Forecast` | `metric: id`, `history_window: TimeSpec`, `horizon: {unit, count}`, `method: run_rate\|linear\|seasonal_naive\|ets`, `interval: float = 0.8` |
| `Retrieve` | `query_text: str (≤ 512 chars, natural language)`, `collections: [policy\|sop\|contract\|targets\|board_pack\|meeting_notes\|product_docs\|kb_articles]`, `filters: [Filter]`, `top_k: int (1–20)`, `require_citation: Literal[true]` |
| `ExtractThreshold` | `retrieve_ref: IRRef`, `field_schema: {name, type: number\|percent\|currency\|duration\|count, unit}` |
| `JoinEvidence` | `data_ref: IRRef`, `doc_ref: IRRef`, `relation: exceeds\|below\|equals\|mentions` |
| `Clarify` | `slot: metric\|entity\|time\|scope`, `options: [{label, value}]` (2–5, policy-filtered), `reason: str` |
| `Abstain` | `reason_code: unsafe_input\|out_of_scope\|not_understood\|denied\|insufficient_evidence\|stale_data`, `user_message: str`, `suggestion: str?` |

`Forecast.method` adds `seasonal_naive` from IF-SYS-106-V01, which IX.6 omits.

*No SQL in IR (IR-V2-04):* no field accepts an expression. Free text is allowed only in
`Retrieve.query_text`, `Clarify.reason/options.label`, `Abstain.user_message/suggestion`;
these never reach a SQL compiler (`query_text` goes to FTS5 as a bound parameter with FTS
syntax characters escaped). A validator test feeds SQL-looking strings into every string field
and asserts the compiler never sees them.

**Consequences.** Router, VQL, semantic engine, constrained SQL and the agent all emit the same
document; the compiler accepts only `MetricQuery` and `TableQuery` (the latter under a stricter
safety profile, §103).

**Satisfies:** U-03, U-07, IR-V2-01, IR-V2-02, IR-V2-03, IR-V2-04, ACC-M05, ACC-M21,
IF-SYS-027, IF-SYS-033, IF-SYS-103-V02, IF-SYS-106-V01, IF-SYS-112-V01, LV-01.

---

## ADR-004 — Semantic model YAML schema

**Status:** accepted

**Context.** XIII.5 shows the authoring format. Metrics need owner, unit, time column,
filters, additivity and golden tests (SM-01); synonyms must not collide silently (SM-02); pack
templates are never auto-certified (SM-03, IF-SYS-113-V03). The XIII.5 example puts SQL
fragments (`expression`, `filters`) in YAML, which sits awkwardly with IR-V2-04 and U-07.

**Decision.** File `semantic/*.yaml` (one or more), top-level keys:

```yaml
semantic_model: {id: acme_pos, version: 7}
entities:      # catalog tables the model uses, with grain
  - {id: bills, table: pos.bills, key: bill_id, grain: one row per bill}
joins:         # join graph (§25); cardinality drives fan-out checks (ACC-M08)
  - {id: bills_outlets, left: bills.outlet_id, right: outlets.outlet_id,
     cardinality: many_to_one, status: approved}   # approved | unreviewed | rejected
calendars:
  - {id: fiscal_in, fiscal_year_start: "04-01", week_start: monday, timezone: Asia/Kolkata}
metrics:       # fields from XIII.5, plus:
  - id: net_sales
    type: sum               # sum|count|count_distinct|avg|min|max|ratio|derived
    expression: bills.sub_total - bills.discount_amount
    numerator: null         # ratio metrics: metric ids, computed SUM/SUM (ACC-M23)
    denominator: null
    distinct_key: null      # required for count_distinct (ACC-M22)
    default_window: {phrase: today}
    freshness_sla: PT2H     # ACC-M13
    visibility: scoped      # scoped | company_aggregate_allowed (OH-04)
    peer_benchmark: none    # none | anonymized (OH-05)
    golden_tests: [rst-net-sales-001, ...]   # >= 3 required to certify (SM-01)
dimensions:    # fields from XIII.5, plus:
  - {id: outlet, column: outlets.outlet_name, key: outlets.outlet_id,
     type: string, pii: false, free_text: false, indexable: true, org_binding: store}
glossary:
  - {term: bikri, maps_to: {metric: net_sales}}
```

- **Owner-authored expressions** (`expression`, metric `filters`) are parsed with sqlglot at
  load time into an AST restricted to: column references inside declared entities, numeric
  literals, string literals, arithmetic, comparison, `AND/OR/NOT`, `IN`, `IS [NOT] NULL`,
  `CASE`, `COALESCE`, `NULLIF`, `CAST` to numeric/date. Anything else (subqueries, function
  calls outside the list, comments, multiple statements) fails lint. They are trusted because a
  named owner authors and approves them; they are never model-authored and never appear in IR
  (IR carries the metric id). This resolves the tension with IR-V2-04/U-07.
- **Certification:** `certified: true` requires `owner`, `unit`, `time.column`, `additive`
  stated, ≥ 3 passing golden tests, and an approval record in the metadata store. Pack-mapped
  metrics load as `certified: false` regardless of YAML (SM-03).
- **Synonym collisions** across metrics, dimensions and glossary are lint errors unless the
  term is listed under `ambiguous_terms:`, which generates a clarification rule (SM-02, RT-04).
- **Units:** every metric declares `unit` (currency|count|percent|ratio|duration|quantity) and
  `currency` when `unit: currency`; mixing units in one aggregate is a compile error (ACC-M11).
- **Versioning:** metric `version` is an integer bumped on any definition change; verified
  queries bound to an older version are quarantined (IF-SYS-100-V04).
- **Value index eligibility:** only `indexable: true` dimensions with `pii: false` and
  `free_text: false` (VI-01, IF-SYS-102-V01). Aliases go in `values_alias` or the owner-edited
  alias table (VI-06).
- Loaded with `yaml.safe_load`, validated by pydantic, then linted (`insightflow lint`).

**Satisfies:** SM-01, SM-02, SM-03, U-02, ACC-M01, ACC-M08, ACC-M10, ACC-M11, ACC-M13,
ACC-M22, ACC-M23, P-04, OH-04, OH-05, VI-01, VI-06, IF-SYS-022…026, IF-SYS-100-V04,
IF-SYS-102-V01, IF-SYS-113-V03, IR-V2-04.

---

## ADR-005 — Metadata store schema (SQLite)

**Status:** accepted

**Context.** SQLite WAL is the core catalog, semantic, audit and task store; FTS5 provides
lexical and value search (VIII.2). Backups and migrations must be zero-cost (ZC-OPS-01/02).

**Decision.**
- One file, `metadata.path` (default `./.insightflow/catalog.db`). On open:
  `PRAGMA journal_mode=WAL; foreign_keys=ON; synchronous=NORMAL; busy_timeout=5000`.
- Startup requires FTS5 and the FTS5 trigram tokenizer (SQLite ≥ 3.34); `doctor --zero-cost`
  already reports this. The document index (`retrieval.index_path`) is a separate SQLite file
  so it can be rebuilt without touching the catalog. The answer cache is the DuckDB file
  `cache.path` (VIII.7).
- **Migrations:** numbered SQL files shipped in the wheel (`catalog/migrations/0001_*.sql`),
  applied in a transaction and recorded in `schema_migrations(version, applied_at, checksum)`.
  `insightflow migrate --dry-run` lists pending steps; a pre-migration snapshot is written with
  the SQLite online backup API (ZC-OPS-01, ZC-OPS-02).
- **Tenancy:** every tenant-scoped table has `tenant_id TEXT NOT NULL` as the leading column of
  its primary key or a covering index; the data-access layer takes `UserContext` and adds the
  predicate itself (IF-SYS-068, IF-SYS-100-V05).
- **Tables (created by the milestone that needs them):**

| Table | Purpose | Milestone |
|---|---|---|
| `schema_migrations` | applied migrations | M2 |
| `sources` | connector id, kind, `dsn_ref` (never the secret), capabilities JSON | M2 |
| `catalog_snapshots` | source, version, content hash, discovered_at | M2 |
| `catalog_tables`, `catalog_columns` | discovered schema; column type, nullability, `pii_class`, `free_text`, stats | M2 |
| `catalog_relationships` | inferred / declared joins, cardinality, `status` (unreviewed/approved/rejected) | M2 |
| `semantic_models` | tenant, version, YAML hash, YAML text, status, approved_by/at | M3 |
| `metric_versions` | tenant, metric id, version, definition JSON, certified, owner | M3 |
| `golden_results` | metric id, version, case id, result hash | M3 |
| `org_units`, `org_memberships`, `org_snapshots` | hierarchy + versioned snapshots | M7 |
| `policy_snapshots` | version, fingerprint, created_at | M7 |
| `audit_events` | append-only; `prev_hash` → `hash` chain for tamper evidence | M7 |
| `value_index` (FTS5, `tokenize='trigram'`) + `value_index_meta` | normalized/original value, column, tenant, frequency, last_seen | M8 |
| `value_aliases` | versioned, audited aliases | M8 |
| `verified_queries` | IF-SYS-100-V01 fields + status (active/quarantined) | M8 |
| `conversations`, `turns` | only when `privacy.persist_conversations` | M9 |
| `feedback`, `feedback_clusters` | §118 | M19 |
| `eval_runs`, `eval_case_results` | harness results | M13 |
| `tasks` | durable in-process task state (index refresh, digests) | M14 |

**Consequences.** All persistence is a local file the host already backs up; no server.

**Satisfies:** IF-SYS-021, IF-SYS-068, IF-SYS-071, IF-SYS-075, IF-SYS-076, IF-SYS-100-V01,
IF-SYS-100-V05, IF-SYS-102-V05, IF-SYS-109-V04, VI-02, ZC-OPS-01, ZC-OPS-02, ZC-06, OH-03.

---

## ADR-006 — Response contract v2

**Status:** accepted (frozen after Phase 2; changes need human approval)

**Context.** v1 §8 is extended by IX.10 (Part XXII). One contract for all engines and both T1
(embedded) and T2 (sidecar) topologies.

**Decision.** `insightflow.api.AskResponse` (pydantic, `extra="forbid"`), JSON Schema
exported to `schemas/response.v2.json` and mirrored as TypeScript types in `@insightflow/sdk`.

| Field | Type | Notes |
|---|---|---|
| `contract_version` | `"2.0"` | |
| `request_id` | str | runtime-allocated |
| `status` | answered\|needs_clarification\|denied\|unsupported\|partial\|failed\|abstained | v1 §8 |
| `level` | L0…L8 | LV-01 |
| `route` | cache\|verified_query\|semantic\|table_sql\|rag\|agentic\|clarify\|abstain\|deny | |
| `certified` | bool | false if any `TableQuery` contributed (IR-V2-03) |
| `confidence` | `{score: 0–1, band: high\|medium\|low, reasons: [str]}` | XI.3 |
| `answer` | str | = `narrative.short`; kept for v1 compatibility |
| `narrative` | `{short: ≤ 280 chars, full: markdown}` | claim-checked |
| `kpis` | `[{label, value, unit, delta?, delta_pct?, period, metric_id}]` | |
| `data` | `{columns, rows, row_count, truncated, ref?}` | bounded |
| `visualizations` | `[{spec: Vega-Lite, alt_text, data_table_ref}]` | |
| `drivers` | `[{dimension, member, contribution, share_of_change}]` | L6 |
| `forecast` | `{method, horizon, point, interval: {lo, hi, level}, assumptions, backtest_mape?}` | L7 |
| `citations` | `[{doc_id, title, anchor, content_hash, quote}]` | quote ≤ 40 words |
| `provenance` | `{query_ids, ir_hash, ir_version, metric_versions, source_ids, catalog_version, policy_version, policy_fingerprint, level, routing: {route, signals, alternatives, fallbacks}, model: {tier, provider, remote}, timings}` | RT-02 |
| `assumptions` | [str] | persona defaults echoed (P-03) |
| `limitations` | [str] | truncation, staleness, uncertified, unreviewed joins |
| `follow_up_questions` | [str] | |
| `sql` | `[{dialect, text, params_redacted}]` | only if `can_view_sql` (SEC2-09) |
| `actions` | `[{type: drill\|export\|schedule\|promote_to_metric\|feedback, ...}]` | |
| `clarification` | `{slot, options}` | present iff status = needs_clarification |
| `cost` | `{queries, rows_scanned_estimate, model_tier_used, tokens_local, paid_calls}` | `paid_calls == 0` under zero_cost |

Invariants enforced by model validators and contract tests:
`needs_clarification ⇔ clarification`; `denied` carries no `data`, `kpis`, `visualizations`
or `sql`, and uses the same message as "not found" when configured (R1); `certified=false` ⇒
`limitations` contains the uncertified notice and `actions` offers `promote_to_metric` to
owners (IF-SYS-103-V04); every number in `narrative` maps to an evidence cell (ACC-T11);
`cost.paid_calls == 0` when `profile == zero_cost` (IF-SYS-115-V05).

Streaming (`ask_stream`) emits `accepted → understanding → route → (clarification | plan) →
query_started* → kpis → chart → narrative_delta* → claims_verified → done` (IX.11).

Versioning: additive optional fields bump the minor version; removals or meaning changes
bump the major version and need human approval.

**Satisfies:** v1 §8, IX.10, IX.11, U-05, LV-01, RT-02, P-03, SEC2-09, ACC-T11,
IF-SYS-103-V04, IF-SYS-115-V05, IF-SYS-114-V03, IF-SYS-114-V05.

---

## ADR-007 — Zero-cost configuration profile and guard

**Status:** accepted (implemented in Phase 0)

**Context.** VIII.7 defines the profile; ZC-CFG-01 requires startup failure with
`IF-CFG-ZC-VIOLATION` naming the key for "any key that would introduce a remote dependency";
ZC-08 requires Outside-Zero-Cost features to be off by default with an explicit flag and a
startup banner. "Remote dependency" is not defined precisely, so this ADR defines it.

**Decision.**
- Schema = VIII.7 plus the surviving v1 §9 keys (`runtime`, `metadata`, `security`), plus
  `privacy.min_group_size` (OH-07), `models.tiers.*.model_sha256` (SEC2-11),
  `models.tiers.*.base_url`, `observability.metrics_bind/otlp_endpoint`,
  `features.uncertified_sql` (R11) and `connectors`. Unknown keys are rejected
  (`IF-CFG-INVALID`) so typos cannot silently disable a guard.
- `security.default_policy` accepts only `deny`; `require_trusted_user_context` only `true`;
  `connectors[].read_only` only `true`.
- `retrieval.enabled` defaults to `true` (VIII.7) rather than v1 §9's `false`; Part XXII says
  VIII.7 supersedes §9.
- **The guard runs on the raw mapping before schema validation**, so unknown remote keys are
  still named. Rules (see `src/insightflow/config/zero_cost.py`):

| Rule | Remote if |
|---|---|
| ZC-R1 | `privacy.offline_only: false` (treated as remote: it permits outbound calls) |
| ZC-R2 | `privacy.external_model_calls: true` |
| ZC-R3 | `models.allow_remote_fallback: true` |
| ZC-R4 | `models.default_provider` or any `models.tiers.*.provider` ∉ {none, llamacpp, ollama} |
| ZC-R5 | `retrieval.embeddings.provider` ∉ {none, onnx, sentence_transformers} |
| ZC-R6 | `retrieval.vector.engine` ∉ {none, sqlite_vec, duckdb_vss, hnswlib, lancedb} |
| ZC-R7 | `cache.engine` ∉ {duckdb, sqlite, none} or `metadata.store` ≠ sqlite |
| ZC-R8 | any URL-valued string whose host is not loopback (127/8, ::1, localhost, unix sockets) |
| ZC-R9 | any non-empty credential-like key (`api_key`, `access_key`, `auth_token`, `licence_key`, …) |

- `connectors` is exempt from ZC-R8/R9: querying the adopter's existing database in place is
  not new spend (ZC-06). Future host-owned endpoints (alert webhook ZC-OPS-04, digest
  delivery) will be added to the exemption list explicitly when they exist.
- `profile: zero_cost` (default): any finding raises `ZeroCostViolationError`
  (`IF-CFG-ZC-VIOLATION: … <key>=<value> [rule] reason`); credential values are redacted.
- `profile: extended`: findings become Outside-Zero-Cost notices, logged as a WARNING banner
  and listed in the attestation; a remote model additionally requires
  `privacy.external_model_calls: true` and `offline_only: false` (VIII.3 Tier X).
- `insightflow doctor --zero-cost` builds a deterministic attestation: enabled components,
  version, licence (verified from installed metadata where possible, else `declared`),
  network behaviour (`none`/`loopback`/`outbound`), FTS5/trigram availability, config
  fingerprint, and `sha256` over the canonical JSON body. Exit 0 = PASS, 1 = FAIL, 2 = config
  error. `--output` writes the JSON for release evidence.
- DuckDB connections opened by InsightFlow set `autoinstall_known_extensions=false` and
  `autoload_known_extensions=false` (extensions such as `vss` must be pre-installed offline),
  so DuckDB cannot download at runtime (ADR-008).

**Satisfies:** ZC-CFG-01, ZC-CFG-02, ZC-02, ZC-04, ZC-08, IF-SYS-006, IF-SYS-115-V03,
IF-SYS-115-V04, VIII.8 ("No new config key defaults to a remote service").

---

## ADR-008 — Connector contract

**Status:** accepted

**Context.** Connectors preserve dialect semantics (§2), run read-only (§5), honour deadlines,
cancellation and row/byte limits (§3 steps 12–13), report privileges (IF-SYS-114-V02) and data
versions for caching (IF-SYS-112-V02). Connector order: SQLite, DuckDB, PostgreSQL, MySQL.

**Decision.** A `typing.Protocol` in `insightflow.catalog.connectors`:

```python
class Connector(Protocol):
    id: str
    def capabilities(self) -> Capabilities: ...
    # dialect (sqlglot name), param_style, supports_cancel, supports_read_only_session,
    # supports_watermark, max_identifier_length, type_map version
    def check_privileges(self) -> PrivilegeReport: ...        # IF-SYS-114-V02
    def introspect(self, scope: IntrospectScope, limits: Limits) -> CatalogSnapshot: ...
    def execute(self, query: CompiledQuery, limits: Limits, cancel: CancelToken) -> ResultSet: ...
    def data_version(self, tables: Sequence[str]) -> DataVersion: ...  # watermark or TTL
    def close(self) -> None: ...
```

- `execute` accepts only `CompiledQuery`, which only the compiler can construct after the
  safety gateway approves it (private constructor + gateway seal checked at runtime). Raw
  strings cannot reach a connector (U-07, IF-SYS-103-V02).
- Results stream in batches; the connector stops at `max_result_rows` / byte budget and sets
  `truncated=true`; deadlines use SQLite's progress handler and DuckDB's `interrupt()`.
- Driver errors are mapped to structured codes (`IF-EXEC-TIMEOUT`, `IF-EXEC-SYNTAX`,
  `IF-EXEC-PERMISSION`, …); raw database messages never reach models (ACC-M07).
- Types are normalized (DECIMAL → `Decimal`, timestamps with timezone) before evidence.
- **SQLite:** `file:…?mode=ro` URI plus `PRAGMA query_only=ON`. **DuckDB:** `read_only=True`,
  `enable_external_access=false` (no httpfs, no reads outside allowed paths), extension
  auto-install/auto-load off.
- **PostgreSQL / MySQL (later milestones):** psycopg 3 is LGPL-3.0, outside the licence
  allow-list (ADR-009), so the default candidates are pg8000 (BSD-3-Clause) and PyMySQL (MIT).
  Ask the human before adopting either (both make network calls to the adopter's DB).

**Satisfies:** IF-SYS-009, IF-SYS-010, IF-SYS-013, IF-SYS-014, IF-SYS-020, IF-SYS-037,
IF-SYS-038, IF-SYS-039, IF-SYS-114-V02, IF-SYS-112-V02, ZC-02, ZC-06, SEC2-08, ACC-M07.

---

## ADR-009 — Licence policy and licence checker

**Status:** accepted; overrides for `pypdfium2` and `colorama` need human sign-off.

**Context.** ZC-01 lists MIT, BSD-2/3, Apache-2.0, ISC, MPL-2.0, PSF, Zlib, Unlicense. Real
packages also use permissive variants. `uv.lock` has no licence data.

**Decision.**
- **Allowed** SPDX IDs: the ZC-01 list plus permissive variants `MIT-0`, `MIT-CMU`, `HPND`
  (Pillow), `0BSD`, `CC0-1.0` (numpy bundles), `BSL-1.0` (Boost), `Python-2.0`, `blessing`
  (SQLite) and `LicenseRef-Public-Domain`.
- **Denied:** `GPL-*`, `AGPL-*`, `SSPL-*`, `BUSL-*` (Business Source License; not to be
  confused with `BSL-1.0`), `Elastic-*`, `CC-BY-NC*`, `Commons-Clause`.
- **Unknown → fails the gate:** everything else, including `LGPL-*` (weak copyleft not on the
  list; needs a human decision per CLAUDE.md).
- SPDX expressions are evaluated three-valued: `OR` is allowed if any branch is allowed; `AND`
  only if all are; `WITH` exceptions are judged by the base licence.
- Licence source: installed metadata (`License-Expression` → short `License` text via an alias
  table → trove classifiers). The locked version must equal the installed version.
- `licence-overrides.toml` fills gaps only (unparseable text, not-installed forks or
  platform-specific packages). Each entry needs `reason` and `reviewed`; an override can never
  flip a metadata `denied` verdict.
- Scope: every package in `uv.lock`, including extras and dev tools. CI runs the gate on Python
  3.11 and 3.13 because `uv.lock` forks numpy/scipy by Python version; each fork is
  metadata-verified in one of the two runs.
- `llama-cpp-python` is excluded from CI installs (sdist needing a C++ build); its licence is an
  override reviewed from the cached sdist's PKG-INFO and LICENSE.md.
- npm: the pnpm workspace has no dependencies yet; a pnpm licence gate is added in M17 with the
  first dependency.

**Satisfies:** ZC-01, IF-SYS-115-V01, IF-SYS-088, VIII.8 licence gate.

---

## ADR-010 — Network-denial mechanism

**Status:** accepted

**Context.** IF-SYS-115-V02 and VIII.8 require the full suite to pass "with outbound network
blocked at the OS level"; ZC-02 says all suites run that way.

**Decision.** Two layers:
1. **In-process guard** (`tests/conftest.py`, always on): blocks and records non-loopback
   `connect`, `connect_ex` and `getaddrinfo`; any recorded attempt fails the session even if
   the exception was swallowed.
2. **OS-level block** (`scripts/run-offline.sh`, used by `make test-offline` and CI): Linux
   uses a network namespace (`unshare -rn`, or `sudo -n unshare --net` on GitHub runners where
   AppArmor blocks unprivileged user namespaces), so only loopback exists. macOS uses
   `sandbox-exec` with `(deny network-outbound)` except loopback. The script exports
   `INSIGHTFLOW_OS_NETWORK_BLOCKED=1`, which enables `test_os_level_block_is_effective`: it
   bypasses the in-process guard and asserts a raw connect to 1.1.1.1 fails. With no OS
   mechanism the script exits 3 unless `INSIGHTFLOW_ALLOW_INPROCESS_ONLY=1` is set.
- CI installs dependencies first, then runs a negative-control `curl` inside the block,
  the full suite, and `doctor --zero-cost`; the attestation is uploaded as an artifact.
- `sandbox-exec` is deprecated by Apple but still functional; Linux CI is the authoritative run.

**Satisfies:** IF-SYS-115-V02, ZC-02, VIII.8, v1 §2 "No hidden network", v1 §10.

---

## ADR-011 — Toolchain and Python version

**Status:** accepted

**Context.** VIII.2 says CPython 3.10+; CLAUDE.md says Python 3.11+.

**Decision.** `requires-python >= 3.11` (CLAUDE.md is the repo-specific rule and 3.11 adds
`tomllib`, used by the licence checker). The development pin (`.python-version`) is 3.13; CI
tests 3.11 and 3.13 on Linux and 3.13 on macOS. Build backend: hatchling (MIT). The CLI uses
stdlib `argparse` to avoid a dependency. Lockfile: `uv.lock`; `UV_FROZEN=1` in CI.

**Satisfies:** IF-SYS-083, IF-SYS-089 (partially: pinned, reproducible installs), ZC-05.

---

## ADR-012 — Traceability statuses and test layout

**Status:** accepted

**Context.** Part VI lists statuses not_started, designed, in_progress,
implemented_unverified, verified, deferred, rejected. CLAUDE.md uses done|partial|deferred.
Phase 0 instructions say pre-fill `pending`. Part XX names suites `tests/v2/if-sys-…`, while
CLAUDE.md lays tests out by kind (unit, integration, property, security, network_denied,
golden).

**Decision.** `docs/traceability.csv` uses `pending` (= not_started), `partial`
(= implemented_unverified or partly built), `done` (= verified: code + tests + passing results
+ evidence for the acceptance criterion), `deferred` and `rejected`. A row may be `done` only
when its `test_ids` column names passing tests. Tests follow the CLAUDE.md layout; the
traceability `test_ids` column replaces the Part XX `tests/v2/…` paths.

**Satisfies:** Part VI, IF-SYS-098.

---

# Phase 1 addenda (2026-11-26)

These ADRs record decisions taken while implementing M1–M5. They refine ADR-002/003/004/008
without changing any frozen contract; where an earlier ADR is refined, the refinement is
stated explicitly.

| ADR | Title | Status |
|---|---|---|
| 013 | Compiler plan, time semantics and fan-out rules | accepted |
| 014 | Certification workflow and governance roles | accepted |
| 015 | No end-user execution path before the policy engine | accepted |
| 016 | Phase 1 limitations accepted on purpose | accepted |

## ADR-013 — Compiler plan, time semantics and fan-out rules

**Status:** accepted

**Context.** ADR-003 left the concrete shape of relative time ranges open; XIII.5 shows a
per-row timezone (`timezone: outlet.timezone`); ACC-M08 says fan-out must be "rejected or
rewritten with pre-aggregation".

**Decision.**
- **Relative ranges (refines ADR-003):** `{kind: relative, unit, offset ≤ 0, count ≥ 1,
  to_date}` = `count` periods ending at the period `offset` from the current one, resolved in
  the principal's timezone and the metric's calendar against an injected `now`. `to_date` cuts
  the last period at the elapsed time of the current period, so "last month to date" compares
  equal elapsed time (ACC-M12); elapsed time longer than a shorter month is clamped to that
  month's end. Absolute ranges are naive wall-clock `[start, end)` in the principal's zone.
- **Time columns (narrows XIII.5):** each metric's time column declares one IANA zone (the
  zone its naive values are recorded in) and `type: timestamp | date`. Windows are converted
  from the principal's zone to the column's zone (DST-correct via zoneinfo). **Per-row zones
  are not supported**: the schema requires an IANA name, so `outlet.timezone` fails
  validation. SQLite timestamps must be ISO text (`YYYY-MM-DD HH:MM:SS`, `T` separator also
  works); bounds are bound as text. Date columns use whole-day bounds.
- **Plan:** one aggregate `SELECT` per atomic metric (base entity, joins along the graph,
  owner filters + query filters + window in `WHERE`); with more than one atomic metric each is
  a CTE, combined over the `UNION` of their dimension keys with null-safe joins, so a member
  present in one metric but not another is kept. Ratios are `CAST(num AS REAL/DOUBLE) /
  NULLIF(den, 0)` at the requested grain (ACC-M23); derived formulas apply the same division
  rule. Dimensions with a `key` group and tie-break on the key (ACC-M21); ordering is explicit,
  then keys/period ascending, `NULLS LAST` in both dialects.
- **Fan-out (ACC-M08): reject, never rewrite yet.** Two rules: (1) a dimension or filter that
  is only reachable through a one-to-many / many-to-many traversal from the base entity is
  refused for `sum/avg/count` (allowed for `count_distinct/min/max`), error
  `IF-COMPILE-FANOUT`; (2) lint refuses `sum/avg/count` whose aggregated columns live on an
  entity joined many-to-one from the base (it would repeat that value once per base row).
  Pre-aggregation rewrites are deferred; refusing is the honest default.
- **Seal (implements ADR-008):** the gateway signs `(dialect, sql, param names)` with a
  per-process HMAC key (`insightflow/_seal.py`); connectors verify before executing. It is
  defence in depth against accidental raw-string execution, not a boundary against code in
  the same interpreter.
- **Gateway:** allow-list of sqlglot node classes and functions per dialect, re-parsing the
  final SQL text; tables limited to the semantic model's entities and CTEs.

**Satisfies:** ACC-M08, ACC-M12, ACC-M21, ACC-M23, IR-V2-04, IF-SYS-026, IF-SYS-034,
IF-SYS-036, U-07.

## ADR-014 — Certification workflow and governance roles

**Status:** accepted

**Decision.** `certified: true` in YAML is a request (lint enforces SM-01 prerequisites when it
is set). A metric version is certified only by an approval record in `metric_approvals`,
which `certify` writes when: the metric has an owner, a time column (atomic types), an explicit
`additive` flag, at least three golden tests, every golden test passed for **this version**,
and every component metric (ratio/derived) is itself certified. A version bump therefore drops
certification until the tests pass again (IF-SYS-100-V04 analogue). Metric definitions are
recorded per version; changing a definition without bumping the version is refused
(`IF-STORE-VERSION-CONFLICT`). Only the metric's owner (`UserContext.user_id == owner`) or a
principal holding one of `security.certifier_roles` (default: none) may run its golden tests
or certify it. The compiler marks a query `certified` only if every metric and component is
approved and no unreviewed join is used.

**Satisfies:** SM-01, SM-03, IF-SYS-113-V03, IF-SYS-022, IF-SYS-023.

## ADR-015 — No end-user execution path before the policy engine

**Status:** accepted

**Context.** Phase 1 delivers connectors, compiler and gateway, but row/column/metric policy
(M7) does not exist yet. Security must be enforced outside the model and deny by default.

**Decision.** The public client exposes `compile()` (returns sealed SQL, no data) but **no
API that executes a query and returns rows to a principal**. Execution happens only inside
governance operations (golden tests) restricted by ADR-014, and through connectors used
directly by trusted host/operator code. `ask()` and an execution coordinator arrive with M6/M7/M9.

**Satisfies:** v1 header "Security: deny by default", U-04 (by not bypassing it), CLAUDE.md
non-negotiable 4.

## ADR-016 — Phase 1 limitations accepted on purpose

**Status:** accepted

- **SQLite money precision:** SQLite stores `DECIMAL` as `REAL`, so sums carry binary float
  error (measured: `171879.83000000002` where DuckDB returns `171879.83`). Values are returned
  as `Decimal(str(float))`, never rounded silently; golden tests use relative tolerance 1e-9
  (ACC-T02). For exact money use DuckDB or integer minor units.
- **DuckDB file sources:** `enable_external_access=false` + `lock_configuration` mean the DuckDB
  connector cannot read CSV/Parquet files. A file connector with an explicit allowed-directory
  list is planned (v1 §19).
- **PII heuristics** are name-based and conservative; false positives only block indexing.
- **sqlglot log noise:** when the gateway rejects non-SELECT text, sqlglot may log
  "Falling back to parsing as a 'Command'" including the statement. Compiled SQL never contains
  user values (they are bound parameters), so no customer data reaches logs this way.
- **Persona scope order** (ADR-002 refinement): frontline < team_lead < manager < analyst <
  finance < vp < founder, used only to choose a default persona, never for access.
- **Constrained text-to-SQL (`TableQuery`) compilation** is not implemented (M15); the compiler
  returns `IF-COMPILE-UNSUPPORTED`. `MetricQuery.compare` is executed by the Compare node (M6).

---

# Phase 2 addenda (2026-11-26)

| ADR | Title | Status |
|---|---|---|
| 017 | Policy file, org hierarchy and row scope | accepted |
| 018 | Pre-freeze schema additions: `MetricQuery.scope`, `Metric.privacy_key` | accepted |
| 019 | Router behaviour for engines not built yet, unknown words, confidence | accepted |
| 020 | Answer cache key and type fidelity | accepted |
| 021 | Normalizer correction policy and value matching | accepted |
| 022 | Response contract v2 is now frozen | accepted |

## ADR-017 — Policy file, org hierarchy and row scope

**Status:** accepted

**Decision.** One owner-authored YAML file (`policy.path`, top-level `policy:`) holds
`version`, `grants` and the `org` model (unit types, scoping roles, bindings, units,
memberships). No policy file means no grants: nothing is visible (deny by default).
- **Grants** are allow-only and union across a principal's roles: `metrics` (ids or `*`),
  `dimensions` (ids or `*`) minus `exclude_dimensions`, `can_view_sql`, and `row_scope`
  (`hierarchy` default, or `all`).
- **Row scope (OH-01/02):** a membership with a role in `scoping_roles` scopes to the unit's
  subtree; any other role scopes to the unit itself. Units carry data keys per bound dimension
  (`keys: {outlet: [3]}`); a binding maps a unit type to a semantic dimension, and the compiler
  injects `<dimension key column> IN (...)` into every atomic SELECT. A metric that cannot reach
  the bound entity without fan-out is refused (`IF-POLICY-UNSCOPABLE`, fail closed). An empty
  scope means nothing is visible (R1). Memberships outside their validity window are ignored
  (OH-06). Host-supplied `UserContext.org_unit_ids` count as member-level units.
- Mapping tables on the customer database (X.3 `mapping_table`) are not read yet; keys live in
  the policy file. Loading the hierarchy from a connector (IF-SYS-109-V01) is deferred.
- **Fingerprint** = SHA-256 over tenant, user, roles, attributes, policy version, hierarchy
  version, resolved metrics/dimensions/filters and SQL visibility; it is part of every cache key.
- **Denials** return one generic message ("That information is not available to you.") whether
  the item is ungranted or does not exist (`deny_as_not_found`, R1).
- **Company aggregates (OH-04):** only via `MetricQuery.scope: company`, only for metrics with
  `visibility: company_aggregate_allowed`, and never with dimensions or dimension filters
  (SEC2-06 differencing).
- **Small cells (OH-07):** metrics declaring `privacy_key` (a people key) carry a hidden
  `COUNT(DISTINCT key)` per cell; the executor blanks values for cells under
  `privacy.min_group_size` and never returns the counts.
- Peer benchmarks (OH-05) and differencing-heuristic alerts (SEC2-06 second half) are deferred.

**Satisfies:** U-04, OH-01, OH-02, OH-03, OH-04, OH-06, OH-07, P-00, IF-SYS-065..068,
IF-SYS-109-V01 (file), V02, V03, V04, V05, V06, SEC2-03, SEC2-05, SEC2-07, R1.

## ADR-018 — Pre-freeze schema additions

**Status:** accepted (made before the Phase 2 freeze, so no approval was required)

`MetricQuery.scope: principal | company` (default `principal`) makes an above-scope aggregate an
explicit request instead of an inference. `Metric.privacy_key` (entity.column) declares the people
key for small-cell suppression. Both are additive with safe defaults; IR hashes of existing
documents changed because the default field is now part of the canonical form.

## ADR-019 — Router behaviour for engines not built yet, unknown words, confidence

**Status:** accepted

- Rules R7 (agentic), R8 (hybrid), R9 (RAG), R11 (table SQL) and R12 (model drafting) are
  evaluated in order as specified. When one matches, the response is `unsupported` with a plain
  reason; the question is never forced down another engine.
- **Unknown words (ACC-M04):** after vocabulary, time, number and value matching, a leftover word
  that looks like a filter value (capitalized in the original, or right after for/of/in/at/
  ka/ki/ke) is never ignored: the user gets close value suggestions to choose from, or the
  question abstains with the word named. Other unknown words are listed under "ignored words" in
  the assumptions and lower confidence.
- **Confidence (IF-SYS-111):** a documented heuristic over route, metric match, value-match
  quality, defaults, certification, truncation and unreviewed joins. It is flagged
  `calibrated: false`, and the band is capped at `medium` until isotonic calibration on the golden
  corpus exists (M13), because XI.3 defines `high` as ≥ 97% measured precision.
- Running periods ("this month vs last month", growth on the current quarter) are compared on
  equal elapsed time (to-date) by default (ACC-M12); the assumption is stated.

## ADR-020 — Answer cache key and type fidelity

**Status:** accepted

Key = SHA-256 over tenant, policy fingerprint (which includes the hierarchy version), IR hash, the
compiled statements with their bound parameters, connector data version, metric versions,
approved metric versions, locale, persona, source and SQL visibility. Bound parameters are part
of the key, so "today" asked on another day never hits yesterday's entry. Entries are typed JSON
(Decimal/date/datetime tagged), so a cache hit returns exactly the values of a fresh answer, with
the original lineage (query ids, metric versions) and a new request id. Only `answered` responses
are cached. Proactive warmup (IF-SYS-112-V04) is deferred.

## ADR-021 — Normalizer correction policy and value matching

**Status:** accepted

- Spelling correction targets only the domain vocabulary (metric/dimension terms and synonyms),
  never English or Hinglish function words or negations; only tokens of 5+ characters are
  corrected; ties are never guessed. Measured motivation: before this rule, "will" was corrected
  to "bill" and "mean" to "mein".
- Value matching (VI-04): exact → normalized → alias → whole-word partial (never auto-picked when it
  is only part of a value) → fuzzy, scored as the best of trigram overlap and edit-distance
  similarity (≥ `valueindex.fuzzy_threshold`, default 0.8) → clarification with up to 5 options.
  Value spans never start or end on a function word.
- Hindi (Devanagari) words are mapped through the dictionary first, with a simplified
  transliteration as a matching aid only. Answers are composed in English for now (LG-03 deferred).
- `kal` is read as yesterday unless a future cue is present, in which case the question is treated
  as future (L0/L7), per LG-02.

## ADR-022 — Response contract v2 is now frozen

**Status:** accepted

The contract in `src/insightflow/api/response.py` implements ADR-006 with validators for its
invariants. Per CLAUDE.md, any change from here on needs human approval. Fields reserved but
empty in Phase 2: `visualizations` (M11), `drivers` (M15), `forecast` (M15), `citations` (M14).
`narrative.full` is a deterministic markdown table; persona styles arrive in M12. `ask_stream`
(IX.11) is deferred to M12, because claim verification (M10) must precede streamed narrative.
