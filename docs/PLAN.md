# InsightFlow implementation plan

Maps spec Part V (phases 0–10) and Part XXI (phases 11–20) onto ordered milestones for this
repository. The order follows the Phase 0 instructions. Part XXI sequencing rules still apply:
phases 11–13 come before everything else; Phase 14 (persona + hierarchy) completes before any
multi-user pilot; the agent (Phase 16) cannot ship before the claim checker (Phase 15).

Every milestone ends the same way (CLAUDE.md "Definition of done"): `make lint test
test-offline licences` green, traceability rows updated, measured evidence pasted into
docs/PROGRESS.md, then **stop for review**. Exit criteria below are in addition to that.

Corpus note: Part XVII has 1,628 golden cases. Milestones before M13 use hand-written unit
fixtures plus the RST/RTL golden cases relevant to the milestone; the accuracy targets
(ACC-T*) are measured only once the harness exists (M13).

Legend: *Part V phase / Part XXI phase* in brackets.

## Status (2026-11-28)

| Milestone | Status | Exit criteria (measured) | Deferred out of the milestone |
|---|---|---|---|
| M0 | complete | see PROGRESS.md Phase 0 | — |
| M1 | complete | UserContext/persona invariants tested; import-layer test passes; `doctor --sizing` reports profile L on the dev Mac | ZC-HW-04 enforcement point (model loading, M15) |
| M2 | complete | 50-table snapshot hash identical across runs; 0 writes possible via either connector (sealed DDL/DML/ATTACH/COPY/SET all refused); cancel returns <= 5.7 ms after signal, deadline <= 5.9 ms | PostgreSQL/MySQL (M20); DuckDB file sources (ADR-016) |
| M3 | complete for the RST fixture model | RST-shaped model (9 metrics, 8 dimensions) lints clean against the discovered catalog; all 17 seeded lint defects caught; no draft served as certified | Full RST/RTL pack metric templates from Part XVI (M13) |
| M4 | complete | All 10 node types validated; hash stable over 10,000 random equivalent documents; closed schema rejects ungranted ids | — |
| M5 | complete for MetricQuery | 0 unsafe statements accepted (token fuzz 10k, grammar fuzz 10k with exact oracle, 102 adversarial cases x 2 dialects); compiled RST cases match an independent Python reference on SQLite and DuckDB | TableQuery compilation (M15); RTL fixtures (M13); fan-out pre-aggregation rewrite |
| M6 | complete | Policy-authorized execution; Compare (abs/pct/share_point, period alignment); admission (global concurrency, per-principal rate, per-request budget, scan estimate); `ask()` p95 5.1 ms (scoped) / 4.2 ms (unscoped) on the RST fixture, cache off | Execution coordinator for agent nodes (M15) |
| M7 | complete for file-based policy | 0 unauthorized of 182 cells/totals in a persona sweep; scope = reference for 1,000 random principals; reorg test passes; hash-chained append-only audit with tamper detection | Hierarchy from a connector table; peer benchmarks (OH-05); differencing alerts |
| M8 | complete on in-repo corpora | Number parsing exact (property round trip); entity linking 98/98 with 0 wrong links; VQL 0/34 false matches on hard negatives | 2,000-case date corpus; script-parity measurement; idle-window value refresh |
| M9 | complete for Tier 0 + semantic route | Route accuracy 32/32 on an in-repo labelled set; zero cross-policy cache hits; contract invariants enforced; `explain()` | Golden-corpus route accuracy (M13); `ask_stream` (M12); conversation follow-ups (P34) |
| M10 | complete | Claim coverage of shipped text 5,253/5,253 claims on the golden run; mutation test: 100% of ~1%-corrupted numbers removed; extraction recall 91/91 on a 70-sentence hand-labelled corpus (dev set); reconciliation/sanity/freshness/coverage/null-share checks with failures surfaced as `partial` + limitations | Citation verification IF-SYS-110-V04 (M14); confidence features beyond the IF-SYS-111-V01 vector |
| M11 | complete for S1–S9 | Every produced spec validates against the vendored Vega-Lite 5.21 schema offline; CHF-01..07 tested; alt text claim-verified | S10–S18 (need M14/M15 engines); DB-01..03 dashboards; PNG/PDF rendering |
| M12 | complete | PT-03 jargon test passes for all 7 personas (configurable lists); causal-wording lint; Hinglish/Hindi frames; `ask_stream` fixed event order incl. cache hits and clarification | LV-02..04 structure (needs L6–L8 engines, M15); observed/drivers/hypotheses narrative |
| M13 | complete for RST + RTL | `make eval` offline: 640 phrasings scored (25 skipped), ACC-T01 L1–L5 = 72.2% (384/532, dev-set), ACC-T06 0/386 out-of-fold, ACC-T11 100%, ACC-T12 0, paid calls 0; 120 golden metric tests pass; calibration fitted, stored, loaded | Other 10 packs (XXI-18); `small`/`medium` fixtures not exercised in CI; FX-03 documents (M14); EV-06 private cases; PDF fixtures |
| M14 | complete for lexical retrieval | 0 out-of-ACL chunks (ACL property test, 60 random corpora; 3 eval ACL probes); citation verification before shipping; content-hash refresh; injection flagged and quoted only; ACC-T10 measured **81.5%** (22/27, target 0.98, **not met**, hand-labelled dev set) | Vector ranker and embedder (ADR-031); OCR/XLSX/HTML extraction; background ingestion tasks; idle-window refresh |
| M15 | complete for templates + Tier 1 adapters | ACC-T05 **100%** (16/16); ACC-T03 **82.3%** (56/68, target 0.85, **not met**); ACC-T04 **87.5%** (14/16, exit criterion 100% **not met**: like-for-like target, metric not modelled); 0 model-authored SQL can reach execution (models emit IR only; fuzz); budgets, re-authorization, checkpoints, trace tested | Real-model accuracy (only a scripted loopback server, ADR-036); ACC-M06 self-consistency; Tier 2 planning; multi-agent; S10/S12–S16 charts; IR Forecast target reference (ADR-033) |
| P5 accuracy closure | complete | Part XXI phase 16 exit met on the dev set: ACC-T03 **100%** (68/68), ACC-T04 **100%** (16/16), ACC-T05 100%. ACC-T01 **95.1%** (506/532). Phase 12 exit (route ≥ 97%) **not met**: 95.6%. All 19 RST + 18 RTL templates modelled and golden-tested. ACC-M08 allocation reconciles exactly. P34 follow-ups. | 24 unattributable breakdowns refused (ADR-040). Calibration not fittable on a corpus with < 10 errors per route (ADR-043). Hinglish metric-less turn 1. |
| M16 | complete for 10 packs (declarative) | ECM, SAS, FIN, CRM, INV, HRP, MKT, SUP, MFG, LOG are YAML only. Every pack lints clean (incl. card vocabulary). 648/648 golden metric tests against the Python reference; 216 metrics certified; 135 of 137 cards modelled (2 MEDIAN unsupported). 12-pack golden corpus (3,074 phrasings): ACC-T01 **93.4%**, T03 **92.7%**, T04 **100%**, T05 **96.9%**, T09 95.1% (**not met**), T12 0 | small/medium sizes not run in CI; `snapshot_date` trends slow; MEDIAN; template-generated doc questions; pack upgrade/migration |
| M17 | complete | Contract tests shared with Python pass (T2 = T1 from Python and from the TS SDK); SDK 162/162; Playwright + axe (WCAG 2.2 AA tags) 29/29, also offline; bundle has no CDN URL; npm licence gate 0 not allowed | Sidecar pulled forward from M18 (ADR-048); OpenAPI, Python framework adapters, PHP client stay M18; manual screen-reader audit |
| M18 | complete except Studio | Adoption path run end to end and timed on Python (T1), Node and PHP (T2) host apps (docs/eval/adoption-path.md); adapter matrix 100/100 on 5 hosts; T1 = T2 from Python, TS and PHP clients; OpenAPI 3.1 valid and response-checked; MCP stdio; digests per-recipient | Studio (M19, ADR-050); digest PDF/PNG; third-party OpenAPI codegen run |
| M19 | complete (Studio included) | Feedback-to-fix loop with sandbox regression guard and four-eyes; drift + calibration alerts; schema-change quarantine; Studio (Playwright + axe 0 violations); browser profile parity 18/18 in DuckDB-WASM, refusals for tampered/expired/oversize extracts | Extracts are typed CSV, not Parquet (ADR-051); no in-browser question understanding |
| M20 | complete; four items need sign-off (ADR-052/053) | Fault-injection suite: 12 local + 8 server tests, no acknowledged write lost to SIGKILL; release dry run offline with byte-identical rebuilds, CycloneDX SBOM (254 components), both licence gates, attestation, SHA256SUMS; T1–T4 within the profile S budget (peak RSS 70–81 MB, warm p95 ≤ 0.18 s) on the dev Mac; PostgreSQL 14/18 and MySQL 9.5 at 819/819 golden tests | Real profile S hardware run; ZC-OPS-04 webhook alerts; ZC-OPS-07 idle-window refresh; SEC2-06/-10; vulnerability scanning; signing and publishing |
| M21 | complete; three items need sign-off (ADR-054) | Security report: 14/14 Part XV controls + 5 baseline checks pass offline (docs/eval/security-report.md); exports need a separate grant, re-run under current policy, capped, watermarked, audited; differencing alerts (live, cache-hit replay, audit-log scan); alert sink with signed loopback webhook; idle-window CPU-capped document refresh measured under the cap | Export button in `<InsightAsk>`; blocking (not just alerting) on differencing; EX-01..04 plugin registrations |
| M22 | complete; three items need sign-off (ADR-055) | Plugin registry (config modules or code) for agent tools + templates, document loaders + ACL mappers, chart types; YAML dictionaries validated; every boundary enforced (schema, policy annotations per call, read-only under zero cost, governed data only, timeouts, accessibility checks, claim-checked alt text); `<InsightAsk>` export button (React + Web Component, Playwright) | New collection names (IR change); router changes for plugin templates; plugin sandboxing beyond in-process enforcement |
| M23 | complete; three items need sign-off (ADR-056) | Pinned tiles store IR and re-run under each viewer's policy (manager 2 outlets, VP 5 on one shared tile; ungranted viewer: no data); persona dashboards; dashboard digests as static HTML per recipient; anonymized peer buckets with ≥ 5 peers and no peer identities; warm-up fills the cache under the CPU cap and dashboards then open from cache | Natural-language triggers for dashboards and peer ranking (response-contract route); PNG/PDF rendering |
| M24 | complete with review hardening (ADR-058); items need sign-off (ADR-057, ADR-058) | Architecture claims U-02/U-03/U-05/RT-05/LG-04/ZC-03/ZC-06 verified by tests (3 defects found and fixed); private adopter cases (EV-06); CSV/Parquet folder sources sealed to their folder, RST 111/111 on both; NF-04 retail calendars matching NRF FY2022-26 and India Apr-Mar default; TX-01..04 in the packs (GST components, aggregator settlement with persona-resolved revenue, payment-mode aliases, optional TDS/e-invoice); eval unchanged, no regressions | Compensation cess (no data); object stores; PNG/PDF digests |
| M25 | complete; two items need sign-off (ADR-059) | Measured on the 12-pack corpus: citation precision 98.8% (was 82.0%), clarification precision 100% (was 85.3%), abstention recall 100% on 96 L0 cases (was 89.6% on 48), route accuracy 95.7% (was 95.1%), LLM-off accuracy 94.4% (was 93.4%); certified metrics never routed to table SQL (two vocabulary gaps fixed); every corpus case phrased in English and Hinglish, gap 0.2 pts; clarify-or-guess as an owner opt-in | ACC-T09 at 95.7% (fan-out corpus combinations, median metrics); ACC-T06 not measurable out of fold (17 wrong answers); IF-SYS-030 |
| M26 | complete; two items need sign-off (ADR-060) | `median` / `percentile` metric types (continuous interpolation) on all 7 sources, 855/855 golden tests incl. SUP's two median cards checked against an independent reference; gateway admits only two ranking window shapes; TableQuery median/percentile where native; eval: LLM-off 95.5%, route accuracy 96.7%, hybrid L8 100%, no regressions | Driver split for 'why did the median rise' (no exact decomposition); ACC-T09 0.3 pts short |
| M27 | complete; two items need sign-off (ADR-061) | Follow-ups: compare with another period, grain/trend, 'why?', pronoun and Hinglish markers on top of slot changes; 40/40 repo conversations (en + Hinglish) equal their standalone answers; conversation state in local SQLite (survives restarts, shared by workers), bound to tenant/user/policy/model version, TTL + caps, forget + purge; eval unchanged, no regressions | No follow-up from document/agentic answers; no HTTP forget route (contract); spec Hinglish follow-ups whose first turn names no metric |
| M28 | complete; one item needs sign-off (ADR-062) | ACC-T06 measured out of fold again: 28/11,230 confident-wrong (0.25%, 95% CI 0.17–0.36%), 5 folds grouped by case, pooled over 4 fixture variants; high-band precision 99.7%; shipped golden-corpus calibration (opt-in); adopters fit their own from private cases; scores below the fit stay uncalibrated; cache keyed by calibration version | GA target (≤ 0.1%) not met; agentic fit is a single block; builtin calibration off by default |
| M29 | complete; one item needs sign-off (ADR-063) | Agentic raw score from the plan's own checks (reconciliation, hidden values, forecast error, match quality, certification, truncation); hidden small cells no longer read as zeros; breakdowns that add up ranked first and a gap stated in the answer; calibrated scores never rounded up across a gap; unattributed rows no longer named as a breaching entity; ACC-T06 20/11,230 (0.18%, 95% CI 0.11–0.27%), agentic 0 confident-wrong of 1,910 | Agentic factors are heuristic; GA target (<= 0.1%) not met; GC-HRP-0038 waived (passed before on hidden values) |
| M30 | complete; one item needs sign-off (ADR-064) | The study lists every confident-wrong answer with its fixture; grain words inside metric names ignored; role-default metric picks scored as interpretations with a stated reason; 5 self-contradictory spec cases corrected through errata.yaml (golden.yaml untouched); ACC-T06 0/11,230 out of fold (95% CI 0.00–0.03%) | Development-set result (the fixed cases are the ones the study found); calibrated probabilities reach 1.0; errata need upstream sign-off |
| M31 | complete | 'High' needs evidence: a calibration block's 95% lower bound must show >= 97% precision (XI.3), otherwise capped at medium with a reason; shown probability never 1.0 (floored, <= 0.999); one calibrated-confidence function for every route; estimator unchanged after measuring two alternatives (ADR-065); ACC-T06 measured again (__T06__) | __LIMITS__ |


---

### M0 — Foundation and plan *(V-0, XXI-11 partial)* — **this phase**
- **IDs:** ZC-01, ZC-CFG-01, ZC-CFG-02, IF-SYS-115-V01, -V02, -V03, -V04 (partial), IF-SYS-006 (partial), IF-SYS-002, IF-SYS-098.
- **Modules:** `config/` (schema, loader, zero_cost, licences, attestation), `cli/main.py`, `errors.py`.
- **Tests:** `tests/unit/config/*`, `tests/unit/cli/test_doctor.py`, `tests/property/test_zero_cost_property.py`, `tests/network_denied/test_network_denied.py`.
- **Exit:** ADR-001…012 written; guard rejects every ZC-R rule with the key named; attestation hash deterministic; licence gate passes on uv.lock with no denied package; OS-level block demonstrated by negative control.

### M1 — Config, runtime lifecycle, UserContext *(V-1, XXI-11)*
- **IDs:** IF-SYS-003, IF-SYS-006, IF-SYS-007, IF-SYS-080 (error model), ZC-HW-01…04 (`doctor --sizing`), ZC-OPS-03 (`doctor` health), P-00, P-01 (role→persona map), OH-06, ADR-001 layering.
- **Modules:** `context/` (UserContext, persona mapping), `api/client.py` (`InsightFlow.from_config`, open/close, deadlines, cancellation token), `obs/` (JSON logs with redaction), `cli` (`doctor --sizing`).
- **Tests:** UserContext validation (missing tenant → `denied`, expired grant fails closed); persona mapping incl. unknown role → `frontline`; lifecycle open/close/reload idempotence; log-redaction test (no DSN or secret in logs); import-layering test.
- **Exit:** `InsightFlow.from_config()` works on the default profile offline; 100% of UserContext invariants covered; import-layer test passes; `doctor --sizing` reports host profile S/M/L from a measured micro-benchmark.

### M2 — Catalog + SQLite/DuckDB connectors *(V-1)*
- **IDs:** IF-SYS-009, -010, -013, -014, -020, -021, -075, IF-SYS-114-V02, IF-SYS-112-V02 (watermark API), ZC-OPS-01, ZC-OPS-02, ZC-06.
- **Modules:** `catalog/connectors/{base,sqlite,duckdb}.py`, `catalog/discovery.py`, `catalog/store.py` + migrations (ADR-005), `cli` (`connect --read-only-check`, `discover`, `backup`, `migrate --dry-run`).
- **Tests:** connector contract suite run against both connectors; write attempts rejected (`mode=ro`, `query_only`, DuckDB `read_only`); DuckDB external access and extension autoload disabled; privilege report warns on writable credentials; introspection of RST/RTL fixture schemas; deadline/cancel tests; migration + backup/restore round trip; interrupted-migration test.
- **Exit:** discovery of a 50-table fixture stores a catalog snapshot whose content hash is stable across runs; 0 writes possible through either connector in the security suite; cancellation returns within 500 ms on a long query (measured).

### M3 — Semantic layer *(V-1)*
- **IDs:** IF-SYS-022…026, SM-01, SM-02, SM-03, ACC-M01, ACC-M10, ACC-M11, ACC-M22, ACC-M23, P-04, VI-01 (eligibility flags), IF-SYS-113-V03.
- **Modules:** `semantic/` (model, loader, expression allow-list parser, join graph with cardinality, calendars incl. Indian FY, glossary, lint), `cli lint`.
- **Tests:** schema tests for XIII.5 example; expression allow-list fuzz (hypothesis: reject subqueries, functions, comments, multi-statements); synonym collision → clarification rule; certification requires owner + 3 golden tests; unit-mixing error; fiscal-calendar boundary tests.
- **Exit:** RST and RTL pack metric templates (from Part XVI) load and lint clean as drafts; lint catches 100% of seeded defects in a defect fixture set; no draft metric is reported certified.

### M4 — Canonical IR v2 *(V-2, XXI-12)*
- **IDs:** IF-SYS-027, IF-SYS-033, U-03, IR-V2-01…04, ACC-M05, LV-01.
- **Modules:** `ir/` (nodes, document, validation, canonical hashing, JSON Schema export with per-request enums).
- **Tests:** one valid + invalid fixture per node type; DAG cycle/depth/node-count limits; hash invariance under key order and node renumbering (property test); SQL-in-string injection into every string field never reaches the compiler interface; schema export snapshot.
- **Exit:** all 10 node types validated; hash stable over 10k random equivalent documents; JSON Schema rejects unknown IDs.

### M5 — Compiler + safety gateway *(V-1, XXI-17 partial)*
- **IDs:** IF-SYS-034, -035, -036, ACC-M08 (fan-out), ACC-M11, ACC-M21, ACC-M23, IF-SYS-103-V05, SEC2-08 (cost estimate input).
- **Modules:** `compile/` (MetricQuery → sqlglot AST → SQLite/DuckDB SQL with bound parameters; sealed `CompiledQuery`; safety gateway: single SELECT, allow-listed functions, no DDL/DML/PRAGMA/ATTACH, depth limits; fan-out pre-aggregation).
- **Tests:** golden SQL snapshots per dialect for RST/RTL metric cases; SQL AST fuzzing of the gateway (every disallowed construct rejected); fan-out fixture that double-counts without the check; ratio-at-grain tests; tie-breaking tests.
- **Exit:** 0 unsafe statements accepted in a fuzz run of ≥ 10k generated ASTs (count reported); compiled RST/RTL metric cases match reference SQL results on fixtures.

### M6 — Execution *(V-2)*
- **IDs:** IF-SYS-037, -038, -039, -078, SEC2-08, ZC-OPS-06, ACC-M13 (freshness metadata), ACC-M14.
- **Modules:** `execute/` (coordinator, admission control by estimated cost, per-principal budgets, row/byte caps, result normalization).
- **Tests:** admission rejects over-budget plans; concurrent-query cap; truncation flagged; Decimal precision preserved; empty vs no-data distinction.
- **Exit:** p95 L1–L4 execution overhead (excluding DB time) measured and recorded on the `tiny` fixture; no request exceeds configured rows/bytes in a load test.

### M7 — Policy + org hierarchy *(V-7, XXI-14)*
- **IDs:** IF-SYS-065…068, -071, U-04, IF-SYS-108-V01…V04, IF-SYS-109-V01…V06, OH-01…07, P-00…P-03, PT-02, PT-04, SEC2-03, SEC2-05, SEC2-06, SEC2-07.
- **Modules:** `policy/` (RBAC, org hierarchy ingestion + subtree scope, RLS predicate injection per IR node, column/metric ACL, small-cell suppression, aggregate publication, policy fingerprint), `audit/` (hash-chained log).
- **Tests:** property test scope = reference for 1,000 random principals; scope-escape corpus per persona; differencing tests; small-cell HR fixture; reorg invalidation; audit chain tamper detection.
- **Exit:** 0 unauthorized rows/fields across the persona security corpus (ACC-T12); reorg test passes.

### M8 — Normalizer + value index + VQL *(XXI-13)*
- **IDs:** IF-SYS-101-V01…V06, IF-SYS-102-V01…V05, IF-SYS-100-V01…V07, VI-01…06, ACC-M02, ACC-M04, ACC-M24, ACC-M25, LG-*, NF-* (Part XIV), SEC2-04, SEC2-14.
- **Modules:** `normalize/` (en, hinglish, hi; lakh/crore numbers; relative dates in tz + fiscal calendar), `valueindex/` (FTS5 trigram, bounded refresh, alias table), `vql/` (entries, slot filling, BM25 matching, quarantine, promotion workflow).
- **Tests:** numeric parsing property tests; 2,000-case date corpus incl. FY/DST boundaries; negation-pair corpus; script parity; value corpus (abbreviations, typos, Hinglish); policy-filtered suggestions; hard-negative VQL pairs.
- **Exit:** number parsing 100%; date corpus 100% vs reference; entity-link accuracy ≥ 98% on the value corpus; VQL false-match ≤ 0.2% on hard negatives (all measured, reported in PROGRESS).

### M9 — Router, understanding, ask API, answer cache *(V-2, XXI-12)*
- **IDs:** IF-SYS-099-V01…V08, RT-01…RT-06, U-01, U-06, U-08, LV-01…05, IF-SYS-028…032, IF-SYS-112-V01…V04, IF-SYS-074, IF-SYS-077 (streaming order), SEC2-07.
- **Modules:** `understand/` (Tier 0 pattern grammar from Part XIX, level classifier), `router/` (signals, R1–R13 decision table, fallbacks, explain), `cache/` (DuckDB, LRU, key composition), `api/` (`ask`, `ask_stream`, `explain`, AskResponse v2 per ADR-006).
- **Tests:** table-driven test per rule and threshold boundary; signal determinism property test; replay test; early-deny with zero engine invocations; cache isolation; streaming event order; response contract tests on T1.
- **Exit:** route accuracy on the RST+RTL route subset measured (target ≥ 97% is asserted only from M13 on); zero cross-policy cache hits.

### M10 — Verification + evidence + claim checker + confidence features *(XXI-15)*
- **IDs:** IF-SYS-040, -092, IF-SYS-110-V01…V04, IF-SYS-111-V01, ACC-M09, ACC-M10, ACC-M13, ACC-M14, ACC-M15, ACC-T11, U-05.
- **Modules:** `verify/` (totals reconciliation, sanity bounds, null share, freshness), `evidence/` (bundle model), `claims/` (extraction across number formats incl. lakh/crore, matching with derivations, remediation), `confidence/` (feature vector).
- **Tests:** claim corpus (extraction recall); mutation tests injecting wrong numbers into narratives; reconciliation fixtures with join bugs; citation-span verification.
- **Exit:** 0 unmatched numbers shipped in mutation tests; extraction recall measured on the claim corpus (target ≥ 99.5%).

### M11 — Charts *(V-3)*
- **IDs:** IF-SYS-042, -043, -044, CH-01…05, CHF-01…07, DB-01…03, EX-03.
- **Modules:** `charts/` (result-shape classifier, Part XII selection table, Vega-Lite builder, alt text, data table, uncertified badge).
- **Tests:** shape → chart snapshot per XII.3 row; spec validates against the Vega-Lite JSON Schema (vendored, offline); a11y checks (alt text, table toggle data).
- **Exit:** every XII.3 row has a passing snapshot; 100% of specs validate offline.

### M12 — Narrative *(V-2, V-3)*
- **IDs:** IF-SYS-041, IF-SYS-108-V03, P-03, P-05, PT-03, LV-02, LV-03, LV-04, IF-SYS-104-V05 (linguistic check), IF-SYS-106-V05.
- **Modules:** `narrative/` (persona templates, jargon lists, observed/drivers/hypotheses structure, uncertainty phrasing).
- **Tests:** jargon test per persona; causal-language lint; every template output passes the claim checker.
- **Exit:** 100% template outputs claim-verified; PT-03 passes for all 7 personas.

### M13 — Eval harness + RST and RTL packs *(V-2, XXI-15/18 partial)*
- **IDs:** EV-01…07, FX-01…04, IF-SYS-063, -096, IF-SYS-113-V01, -V02, -V04, IF-SYS-111-V02, -V03, ACC-T01, ACC-T06…T09, ACC-T12, PT-01, IF-SYS-115-V05.
- **Modules:** `eval/` (case loader, slot/result scoring, per-domain/level/persona/tier/language reports, `paid_calls == 0` assertion), `packs/rst`, `packs/rtl` (YAML, seeded fixture generators, golden cases from Part XVII), `confidence/` calibration fit, `cli eval`.
- **Tests:** harness self-tests; fixture generator determinism (same seed → same hash); pack lint.
- **Exit:** `make eval` produces an offline report for all RST+RTL cases; ACC-T01 (LLM-off, L1–L5) measured and reported per domain. Release target ≥ 70%; confident-wrong ≤ 0.5%.

### M14 — Document RAG *(V-4)*
- **IDs:** IF-SYS-046…052, IF-SYS-076 (tasks), ZC-OPS-07, IX.8.3 rules, SEC2-02, ACC-T10, EX-02, IF-SYS-110-V04.
- **Modules:** `rag/` (ingest, extract via `[docs]` extra, chunk, FTS5 BM25, optional vector, RRF fusion, diversity, ACL pre-filter, citations, abstention), `[vector]`/`[embed]` integration.
- **Tests:** ACL pre-filter tests; injection-in-document corpus; citation precision corpus; incremental content-hash refresh; lexical-only fallback.
- **Exit:** citation precision measured (target ≥ 98%); 0 out-of-ACL chunks retrieved.

### M15 — Models, constrained text-to-SQL, agent templates *(V-5, V-6, XXI-16/17)*
- **IDs:** IF-SYS-057…062, IF-SYS-103-V01…V06, IF-SYS-104-V01…V07, IF-SYS-105-V01…V05, IF-SYS-106-V01…V05, IF-SYS-107-V01…V04, IX.8.5 templates, ACC-M03, ACC-M06, ACC-M07, ACC-M17, ACC-T02…T05, SEC2-01, SEC2-11, ZC-HW-01…04.
- **Modules:** `models/` (none, llamacpp, ollama-on-loopback; closed-schema output; SHA-256 model check), `agent/` (FSM, typed tools, budgets, checkpoints, trace, 7 templates, decomposition, forecast, threshold extraction, evidence join), constrained SQL engine.
- **Note:** model adapters and §103 are not in the Phase 0 ordering list; they are placed here because the agent templates and Tier 1/2 drafting depend on them. Flagged for approval.
- **Tests:** budget-exhaustion chaos tests; per-call re-authorization with injected tool calls; additive decomposition sums exactly (property); mix+rate = Δ within 1e-9; forecast interval always present; SOP threshold corpus; model output fuzz (invalid JSON, unknown IDs, SQL text) all rejected.
- **Exit:** ACC-T04 = 100%; ACC-T03 and ACC-T05 measured on RST/RTL L6–L8 cases; 0 model-authored SQL reaches execution.

### M16 — Remaining 10 domain packs *(XXI-18)*
- **IDs:** IF-SYS-113-V01…V04 for ECM, SAS, FIN, CRM, INV, HRP, MKT, SUP, MFG, LOG; TX-01…04 (GST semantics in FIN/RTL/ECM).
- **Exit:** every pack lint-clean; golden corpus run per pack reported; no regression on RST/RTL.

### M17 — TypeScript SDK + UI *(V-8, XXI-19 partial)*
- **IDs:** IF-SYS-004, IF-SYS-114-V04, UI-01…05, IF-SYS-093.
- **Modules:** `packages/sdk-ts`, `packages/ui` (React + Web Component, vega-embed bundled, no CDN), pnpm licence gate.
- **Exit:** contract tests shared with Python pass; Playwright + axe (WCAG 2.2 AA) suite passes offline; bundle contains no CDN URL.

### M18 — Integrations, CLI completion, digests *(V-8, XXI-19)*
- **IDs:** IF-SYS-114-V01, -V03, -V05, -V06, IF-SYS-084, -090, IF-SYS-117-V01…V04, XIII.2 steps 1–8, XIII.3, SEC2-13.
- **Modules:** `integrations/` (FastAPI, Django, Flask, MCP), sidecar + OpenAPI 3.1, `cli` (init, suggest, studio on loopback, mcp serve, run-job), digests.
- **Exit:** one-day adoption path run end to end on Python, Node and PHP sample apps (timed and recorded); contract tests pass on T1 and T2.

### M19 — Browser profile + feedback loop *(XXI-20)*
- **IDs:** IF-SYS-116-V01…V04, IF-SYS-118-V01…V04, SEC2-12, SEC2-14, ACC-M18, ACC-M19, ACC-M20, IF-SYS-111-V04.
- **Exit:** WASM parity on L1–L5 golden cases within extract scope; feedback-to-fix loop blocked on regressions.

### M20 — Hardening *(V-7, V-9, V-10)*
- **IDs:** v1 §10 release gates, VIII.8, IF-SYS-081, -082, -087…089, -097, ZC-05, ZC-07, ZC-OPS-*, SEC2-*, plus PostgreSQL and MySQL connectors (IF-SYS-011, -012) with the compatibility matrix.
- **Exit:** fault-injection (crash, cancel, outage, store corruption, interrupted migration) suite passes; SBOM + licence report + attestation attached to a release dry-run; Topologies T1–T4 smoke tests pass on host profile S.

### M21 — Security and operations gaps *(after the Part XXI roadmap; chosen by the user)*
- **IDs:** IF-SYS-097, SEC2-06, SEC2-10, ZC-OPS-04, ZC-OPS-07, plus a traceability audit of stale `pending` rows.
- **Exit:** a generated security report covering every Part XV control passes offline; exports and differencing tested end to end; alerts delivered to a loopback webhook with signatures; refresh measured under its CPU cap.

### M22 — Extension points *(follows M21)*
- **IDs:** IF-SYS-008, EX-01, EX-02, EX-03, EX-04, plus the `<InsightAsk>` export button (SEC2-10 UI).
- **Exit:** each extension kind registered from config and from code, exercised end to end on the RST pack, with its safety boundary tested (bad schema, denied annotation, timeout, oversize result, side effects under zero cost, forced collection, inaccessible or untraceable charts); export download in both UI builds.

### M23 — Dashboards, peer benchmarks, warm-up *(follows M22)*
- **IDs:** DB-01, DB-02, DB-03, IF-SYS-044, OH-05, IF-SYS-112-V04, plus a re-check of P-03, P-04, IF-SYS-108-V03.
- **Exit:** a shared tile shows each viewer only their scope; persona dashboard from the KPI set; dashboard digest per recipient; peer benchmark leaks no peer identity or value and refuses groups under 5; warm-up measured under its CPU cap with cache-served views.

### M24 — Verification and India locale *(follows M23; chosen by the user)*
- **IDs:** U-02, U-03, U-05, RT-05, LG-04, ZC-03, ZC-06, EV-06, IF-SYS-019, NF-04, TX-01..TX-04.
- **Exit:** each architecture claim has a test that fails when the claim breaks; file sources and retail calendars pass golden tests on real engines; TX semantics present in the packs with independent references; eval shows no regressions.

### M25 — Accuracy program *(follows M24; chosen by the user)*
- **IDs:** ACC-T07, ACC-T08, ACC-T09, ACC-T10, ACC-M01, ACC-M17, ACC-M25.
- **Exit:** each failing corpus case is grouped by cause; fixes are tested; ACC-T08 and ACC-T10 meet their targets; ACC-M01 is tested across packs; language parity is measured; eval shows no regressions.

### M26 — Median and percentile metrics *(follows M25; chosen by the user)*
- **IDs:** IF-SYS-034, IF-SYS-036, IF-SYS-103-V05, Part XVI SUP median cards.
- **Exit:** median / percentile metrics equal an independent reference on every supported source; the gateway admits nothing wider than the ranking shapes; eval shows no regressions.

### M27 — Conversation context *(follows M26; chosen by the user)*
- **IDs:** IF-SYS-030, IF-SYS-031, Part XIX P34.
- **Exit:** each follow-up form answers exactly as its standalone equivalent; state persists locally, survives a restart, is shared across workers and never crosses tenant, user, policy or model version; eval shows no regressions.

### M28 — Calibration and confident-wrong *(follows M27; chosen by the user)*
- **IDs:** ACC-T06, ACC-M16, IF-SYS-111-V02..V04, EV-06.
- **Exit:** ACC-T06 measured out of fold with confidence intervals and within the release target; a calibration that ships with the release and one adopters fit from their own cases, both installed through the governed path; eval shows no regressions.

### M29 — Agentic confidence *(follows M28; chosen by the user)*
- **IDs:** ACC-M16, ACC-M09, IF-SYS-104-V04, IF-SYS-105-V01/V02, IF-SYS-107-V04, OH-07, IF-SYS-111-V02, ACC-T06.
- **Exit:** the agentic score reflects the plan's own checks and every factor is a stated reason; decompositions never treat a hidden value as zero and say when the parts do not add up; calibration does not erase a lower score; ACC-T06 re-measured with the agentic route reported separately; eval shows no unexplained regressions.

### M30 — Semantic confident-wrong *(follows M29; chosen by the user)*
- **IDs:** ACC-T06, ACC-T01, ACC-M16, P-04, RT-04, EV-02, EV-03.
- **Exit:** each confident-wrong answer of the M29 study diagnosed and either fixed in the engine, given a confidence signal, or recorded as a spec contradiction with an erratum; ACC-T06 re-measured out of fold; eval shows no regressions.

### M31 — Calibration smoothing *(follows M30; chosen by the user)*
- **IDs:** IF-SYS-111-V02, IF-SYS-111-V03, ACC-M16, ACC-T06.
- **Exit:** no answer shows a probability of 1.0; "high" only with evidence of >= 97% precision; ECE stays within the spec's 0.03; ACC-T06 re-measured out of fold; eval shows no regressions.

---

## Proposed Phase 1 (for approval)

Part V Phase 1 is "SDK lifecycle, config, connector contract, schema discovery, metadata catalog,
semantic model, metric tests, and safe SQL compiler". In this plan that is **M1 → M5**, with IR
v2 (M4) pulled forward because the compiler consumes IR. Proposal: run M1–M5 as Phase 1 and
stop for review after M3 (semantic layer) and again at the end of M5.
