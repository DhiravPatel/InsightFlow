# Progress

## Current state: Phase 2 (M6–M9) complete, awaiting review. Phase 3 not started. Nothing committed: the user commits.

Date: 2026-11-26. Host: macOS 27 arm64 (10 CPUs, 24 GB), Python 3.13.11, uv 0.13.10, SQLite 3.53.4,
DuckDB 2.0.1, sqlglot 30.35.0. Package version 0.1.0 (pyproject not bumped in Phase 2).

### What Phase 2 added

| Milestone | Modules | What works |
|---|---|---|
| M6 execution | `execute/coordinator.py` | Nodes run in dependency order; every MetricQuery is authorized by policy before compile; `Compare` (abs / pct / share_point, aligned on keys and period position); admission control (global concurrency, per-principal rate, per-request query budget, scan estimate); small-cell suppression; explicit `IF-EXEC-UNSUPPORTED-NODE` for engines not built yet |
| M7 policy + org + audit | `policy/{model,hierarchy,engine}.py`, `audit/log.py`, migration 0003 | YAML grants (allow-only, union) with metric/dimension ACL and SQL visibility; org forest validation; subtree vs own-unit scope; membership validity windows; row filters injected on dimension keys; fail-closed when a metric cannot be scoped; company aggregates only when published, never broken down; policy fingerprint incl. hierarchy version; append-only hash-chained audit with triggers and `verify` |
| M8 normalizer + value index + VQL | `normalize/{numbers,dates,normalizer}.py` + `dictionaries/builtin.yaml`, `valueindex/index.py`, `vql/library.py` | Indian/international numbers (exact Decimal); relative/absolute/range/month/FY time phrases; Hinglish + Devanagari; negation preservation; spelling correction only toward domain vocabulary; value index (FTS5 trigram) with exact → normalized → alias → partial → fuzzy → clarify and scope-filtered suggestions; versioned audited aliases; verified queries with typed slots, version quarantine, tenant scoping, four-eyes promotion, exemplar selection |
| M9 router + ask | `understand/{parser,guard}.py`, `router/router.py`, `api/{ask,response}.py`, `cache/answer_cache.py`, `narrative/templates.py` | Tier 0 parser (patterns P01/02/04/05/07/08/10/11/12/14/15/26/27; level L0–L8); input guard (injection → abstain, scope-escape → notice); R1–R13 with all signals in provenance; `ask()`, `explain()`; response contract v2 with enforced invariants; deterministic answers from cells only with Indian formatting; answer cache keyed on policy + compiled statements + data version, typed and isolated; uncalibrated confidence capped at `medium` |
| CLI | `cli/main.py` | + `ask`, `explain`, `index-values`, `load-vql`, `audit-verify` |

### Measured results (this machine, 2026-11-26)

- `make lint`: ruff clean, format clean, mypy --strict clean (85 source files).
- `make test`: **647 passed, 1 skipped** (the OS-level proof test). `make test-offline` (sandbox-exec): **648 passed**. In-process guard: 0 outbound attempts.
- `make licences`: 71 packages, all allowed. **No new dependencies in Phase 2.**
- **Security sweep:** 2 scoped personas × 20 questions (including scope-escape phrasing) checked 182 cells/totals; **0 unauthorized**. Org scope equalled an independent reference for **1,000 random principals**. Reorg test: new scope after one reload, no stale cache.
- **Mutation check:** removing row-scope injection in a scratch copy made **13 tests fail**, including the sweep.
- **Correctness:** `ask()` answers match the pure-Python reference for scalar, breakdown, top-N, filters, exclusion, comparisons, trends; the same Koramangala total is returned for the English, Hinglish and Devanagari phrasings.
- **Entity linking (in-repo value corpus, 98 variants):** 98/98 = 100% correct, 0 wrong links. Before the edit-distance fix it was 83.7% (16 unresolved, still 0 wrong).
- **Verified queries:** 3/3 positives matched directly, **0/34** false matches on hard negatives (same words, different metric/dimension).
- **Route accuracy (in-repo labelled set, 32 questions):** 32/32. This is **not** the Part XVII golden corpus (M13).
- **Latency** (`ask()`, cache off, 120 runs each, RST fixture, SQLite): unscoped p50 3.1 ms / p95 4.2 ms; scoped p50 3.5 ms / p95 5.1 ms.
- **Audit:** chain verifies; direct UPDATE is blocked by trigger; after dropping the trigger and editing a row, `verify` reports the broken link.
- Not measured: golden-corpus accuracy (ACC-T*), calibration, latency at 1–10M rows.

### Traceability summary

- v2: **59 done**, 63 partial, 138 pending. v1 subsystems: 44 partial, 54 pending.
- Every `done` row names passing tests.

### Bugs found and fixed during Phase 2 (by tests and smoke runs)

- Spelling correction changed meaning ("will"→"bill", "mean"→"mein", "kaun"→"kyun"): now only domain vocabulary, ≥ 5 chars (ADR-021).
- A misspelled value was silently dropped and the unfiltered total returned: value-like unknown words now clarify or abstain (ADR-019).
- "This month vs last month" compared a partial month with a full one: running periods now compare to-date.
- Cache hits returned strings instead of Decimals and lost lineage: typed cache encoding (ADR-020).
- Fuzzy matching missed one-letter typos (83.7% linking): edit-distance similarity added.

### Known gaps (honest)

- **CI has never run** (no git remote / repo). The Linux network-namespace path is untested.
- Engines not built: RAG, agentic planner, constrained text-to-SQL, model tiers. Such questions get `unsupported`.
- Charts (`visualizations`), streaming (`ask_stream`), persona narrative styles and the claim checker are later milestones; answers are English only (LG-03).
- Policy hierarchy is file-based; no connector ingestion, peer benchmarks or differencing alerts.
- Accuracy numbers above are on small in-repo sets; the 1,628-case golden corpus is M13.
- SQLite money sums carry float error (ADR-016).

### Decisions awaiting sign-off

Phase 0/1 items unchanged. New in Phase 2: ADR-017 (policy file format; keys in the policy file
rather than DB mapping tables), ADR-018 (IR `MetricQuery.scope` and `Metric.privacy_key`, added
before the freeze), ADR-019 (unknown-word rule; confidence capped at medium until calibrated),
ADR-022 (**response contract v2 is now frozen**: changes need approval).

### Next step

Stop for review. Proposed Phase 3 = M10 (verification, evidence bundle, claim checker, confidence
features) → M11 (charts) → M12 (persona narratives, `ask_stream`) → M13 (eval harness with the
RST and RTL packs and the Part XVII cases, calibration).

---

## Phase 1 (complete): M1–M5

Config/lifecycle/identity, read-only SQLite/DuckDB connectors, discovery, WAL metadata store,
semantic layer, IR v2, metric compiler + gateway, golden tests and certification. Phase 1
measurements: 476 passed / 477 offline; gateway fuzz 10k with exact oracle; IR hash 10k;
cancel ≤ 5.7 ms.

## Phase 0 (complete)

ADRs 001–012, plan, traceability, scaffold, zero-cost guard, attestation, licence gate,
network denial.
