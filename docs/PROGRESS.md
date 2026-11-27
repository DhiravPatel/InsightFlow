# Progress

## Current state: Phase 6 (M16, ten more domain packs) complete, awaiting review. Nothing committed: the user commits.

Date: 2026-11-27. Same host and toolchain. **No new package dependency.** Response contract
and IR schema **unchanged**. All twelve Part XVI packs now exist.

### What Phase 6 added

| Area | Modules | What works |
|---|---|---|
| Declarative pack engine (ADR-045) | `packs/declarative/{generator,reference,documents,evaluate}.py`, `packs/framework.py` | A pack is YAML only. One seeded generator: static, entity, driver, child, daily and ledger tables, data quality, anomalies with ground truth. One pure-Python reference that interprets each metric definition with SQL semantics, with no code shared with the compiler. One document builder: data-derived thresholds and targets, a superseded version. |
| Ten packs | `packs/{ecm,sas,fin,crm,inv,hrp,mkt,sup,mfg,log}/` | 137 XVI cards, 135 modelled and 2 MEDIAN declared unsupported. Each pack has fixture, model, pack, policy (org scope), extracted golden cases and cards. |
| Spec vocabulary | `scripts/extract_golden.py` (`cards.yaml`), pack lint `PACK-CARDS` | Card labels and synonyms are extracted from XVI and drift-checked. Lint fails when a model misses one (RST/RTL comply). |
| New metric constructs | `semantic/model.py`, `semantic/lint.py`, `compile/compiler.py`, `compile/dialects.py` | `duration`; `snapshot` (interval or snapshot table, at end or start) including **point-in-time trends** via a period parameter table; cohorts of 0 months; `scope_aliases`. |
| Agent | `agent/templates.py`, `agent/forecast.py`, `agent/runner.py` | on_track projects flows, stocks (level plus forecast change) and fixed components through the metric's formula, including compound metrics (OEE). why_change uses only dimensions reached without fan-out. Growth/retention decomposition. |
| Parser and checks (ADR-046/047) | `understand/parser.py`, `normalize/dates.py`, `verify/{checks,metric_tests}.py` | Comparators inside metric names, member names over inner words, cue words in names and values, "now/abhi", grain words, hyphens. Reconciliation skips stocks over periods. The golden runner ignores small-cell count columns. |

### Measured results (this machine, 2026-11-27)

- `make lint`: ruff, format and mypy --strict clean (**136** source files).
- `make test`: **918 passed, 1 skipped** (OS-level proof test). `make test-offline` (sandbox-exec): **919 passed**. Golden-case and card extraction: no spec drift for all 12 packs.
- `make licences`: 71 packages, all allowed. `make doctor`: zero-cost PASS.
- **Golden metric tests**, compiler on SQLite against the Python reference, tiny, seed 42:

| Pack | Rows | Golden | Certified | Unsupported |
|---|---|---|---|---|
| ECM | 12,623 | 96/96 | 32 | — |
| SAS | 12,822 | 87/87 | 29 | — |
| FIN | 13,955 | 54/54 | 18 | — |
| CRM | 12,802 | 63/63 | 21 | — |
| INV | 11,401 | 66/66 | 22 | — |
| HRP | 18,815 | 57/57 | 19 | — |
| MKT | 14,987 | 45/45 | 15 | — |
| SUP | 10,879 | 48/48 | 16 | first_response_minutes, resolution_hours (MEDIAN) |
| MFG | 11,165 | 72/72 | 24 | — |
| LOG | 10,262 | 60/60 | 20 | — |

- **Golden corpus, `make eval`**: all 12 packs, seed 42, tiny, models disabled, outbound
  network blocked, EV-05 no regressions. Full report in
  `docs/eval/phase6-golden-report.md`.

| Measure | Phase 5 (RST+RTL) | **Phase 6 (12 packs)** | Target |
|---|---|---|---|
| Phrasings scored | 640 | **3,074** | |
| ACC-T01 LLM-off, L1–L5 | 95.1% | **93.4%** (2,364/2,530) | ≥ 80% GA |
| ACC-T03 why_change | 100% | **92.7%** (291/314) | ≥ 85% |
| ACC-T04 on_track | 100% | **100%** (86/86) | 100% |
| ACC-T05 policy_breach | 100% | **96.9%** (93/96) | ≥ 90% |
| ACC-T06 confident-wrong (out-of-fold) | not measurable | **0.36%** (10/2,770) | ≤ 0.5% |
| ACC-T07 clarification precision | 85.7% | 85.3% (58/68) | ≥ 80% |
| ACC-T08 abstention recall L0 | 75.0% | 89.6% (43/48) | ≥ 98% — **not met** |
| ACC-T09 route accuracy | 95.6% | 95.1% | ≥ 97% — **not met** |
| ACC-T10 citation precision | 81.5% | 82.0% (64/78) | ≥ 98% — **not met** |
| ACC-T11 claim coverage | 100% | 100% (52,671) | 100% |
| ACC-T12 scope violations | 0 | 0 | 0 |
| Paid calls | 0 | 0 | 0 |

  Per domain, ACC (all levels): CRM 95.2, ECM 91.5, FIN 92.2, HRP 93.9, INV 94.5, LOG 94.5,
  MFG 92.0, MKT 95.9, RST 97.0, RTL 94.2, SAS 96.0, SUP 81.7%. Wall time per phrasing
  p50 16.6 ms, p95 36.8 ms. Calibration: ECE out-of-fold 0.0002; 2,295 of 2,770 answers
  calibrated (routes with ≥ 10 observed errors).

### Honesty notes

- **Development set.** The ten packs were authored in parallel by sub-agents, then gated by
  lint, golden metric tests and the corpus run. Each was iterated against its own Part XVII
  cases, so these are development-set numbers.
- **Reference independence is weaker for the new packs.** The Python reference interprets
  the same definitions as the compiler. It catches compiler defects, but not a definition
  that misrepresents its card's formula (ADR-045); only labels and synonyms are checked
  against the cards.
- **Fixtures are small and synthetic.** "Tiny" sizes only. Deviations from XVI are listed
  per pack in its YAML: extra tables and dimensions, approximations stated in metric
  descriptions.
- **Anomalies.** The injected anomaly is ranked first in 22 of 314 L6 phrasings (RST/RTL
  only), because one-week effects are below month-over-month noise at this size. Three
  packs carry their second anomaly in a column expression, without a ground-truth record.
- **Document questions.** ACC-T10 questions for the ten packs are template-generated, not
  hand-labelled.
- **No real model** was run in this phase.

### Where the remaining failures come from (3,074 phrasings)

- **SUP MEDIAN cards:** 34 phrasings, unsupported by design.
- **Correct refusals:** spend or cost not attributable to products, riders or reasons;
  footfall and shrinkage as in Phase 5; quotas without a region; durations by fan-out
  dimensions.
- **Conversation and L0:** Hinglish turn 1 without a metric, "only the top 3", the
  scope-escape case answered in scope, and unobservable L0 questions that clarify instead
  of abstaining.
- **Engine gaps (ADR-047):** single-letter member values, "90+ debtors", loose clause
  binding when two clauses share a word.

### Traceability summary

- v2: **140 done**, 68 partial, 62 pending, 1 deferred. v1 subsystems: 66 partial, 32 pending.
- Every `done` row names existing, passing test files (checked by script).

### Decisions awaiting sign-off

- ADR-045: declarative packs and the reference-independence limit.
- ADR-046: point-in-time trends, scope aliases, fan-out-free decomposition.
- ADR-047: engine fixes and known gaps.
- Per-pack modelling choices, recorded in each `pack.yaml`, `fixture.yaml` and metric
  description. Examples: CRM pipeline coverage, HRP average headcount from weekly rows, FIN
  DSO day count, INV days of cover over the requested period.

### Next step

Stop for review. Proposed Phase 7:

- **M17:** TypeScript SDK and `<InsightAsk>` UI.
- **Alternatively, accuracy hardening first:** a held-out evaluation set for calibration and
  generalization, a `snapshot_date` trend rewrite, single-letter values, and clause binding
  in policy_breach.

---

## Phase 5 (complete): accuracy closure


Date: 2026-11-27. Same host and toolchain. **No new package dependency.** Response contract
and IR schema **unchanged**. One additive public keyword: `conversation_id` on `ask`,
`ask_stream` and `aask`. Phase 5 targets the Part XXI exit criteria still open after Phase 4:
phase 12 (route accuracy) and phase 16 (ACC-T03 ≥ 85%, ACC-T04 = 100%).

### What Phase 5 changed

| Area | Modules | What works now |
|---|---|---|
| Wrong-metric guard (ADR-041) | `understand/parser.py`, `router/router.py`, `api/ask.py` | "sales per sq ft", "sales per employee" and "like-for-like sales" are never answered as Net sales. They abstain and name the phrase; no model draft or document quote stands in. Cue words inside metric names do not fire. "customers" and "growth" are declared ambiguous terms. |
| Two-stage metrics (ADR-039) | `semantic/model.py` (`per_entity`, `time_shift_days`, `cohort`), `semantic/lint.py`, `compile/compiler.py`, `compile/dialects.py`, `packs/refcalc.py` | `repeat_rate`, `table_turnover`, `sales_per_sqft`, `like_for_like_growth` modelled. New customers are scoped through their first bill, and new members through their home store. RTL `stores.opened_on`; Noida opens 2025-12. |
| ACC-M08 allocation (ADR-040) | `semantic/model.py` (`Allocation`), `compile/compiler.py`, `packs/rst/model.yaml` | Bill-level sums by item, category or payment mode, split pro rata. Breakdowns reconcile exactly to the total, and the split is disclosed in plain words. Two allocations, or an unattributable breakdown, are refused. |
| Follow-ups (ADR-042) | `api/conversation.py`, `understand/followup.py`, `api/ask.py`, `api/client.py`, `eval/runner.py` | "and last month?", "only the top 3", "what about orders?" and their Hinglish forms. State is per tenant, user and policy, bounded and expiring; follow-ups are re-authorized. |
| Agent growth metrics (ADR-044) | `agent/templates.py` | LFL on-track: forecast components, last year's actuals, the metric's own formula, conservative interval. LFL why: exact mix/rate on the growth ratio. Members are shown as growth, and differences in points. |
| Fixes (ADR-042/043) | `api/ask.py`, `claims/checker.py`, `confidence/calibration.py`, `eval/report.py` | Cache hits no longer replay another question's assumptions. "Chicken 65" rows are no longer removed by the claim checker. Calibration requires ≥ 10 observed errors per route. |

### Measured results (this machine, 2026-11-27)

- `make lint`: ruff, format and mypy --strict clean (**132** source files).
- `make test`: **875 passed, 1 skipped** (OS-level proof test). `make test-offline` (sandbox-exec): **876 passed**.
- `make licences`: 71 packages, all allowed. `make doctor`: zero-cost PASS.
- Pack golden metric tests (compiler vs pure-Python reference): all pass for RST and RTL, including 6 allocated breakdowns and every new metric.
- **Golden corpus, `make eval`** (RST + RTL, seed 42, tiny, models disabled, network blocked; EV-05 no regressions). Full report in `docs/eval/phase5-golden-report.md`:

| Measure | Phase 4 | **Phase 5** | Target |
|---|---|---|---|
| ACC-T01 LLM-off, L1–L5 | 72.2% (384/532) | **95.1%** (506/532) | ≥ 70% release, ≥ 80% GA |
| Result match, L1–L5 executable | 70.8% | **93.5%** (486/520) | (Tier 1 target) |
| ACC-T03 why_change (L6) | 82.3% (56/68) | **100%** (68/68) | ≥ 85% |
| ACC-T04 on_track (L7) | 87.5% (14/16) | **100%** (16/16) | 100% |
| ACC-T05 policy_breach (L8) | 100% | 100% (16/16) | ≥ 90% |
| ACC-T07 clarification precision | 47.1% | **85.7%** (12/14) | ≥ 80% |
| ACC-T08 abstention recall, L0 | 75.0% | 75.0% (6/8) | ≥ 98% — **not met** |
| ACC-T09 route accuracy | 78.4% | **95.6%** (612/640) | ≥ 97% — **not met** |
| ACC-T06 confident-wrong | 0/476 | **not measurable** (no route calibratable) | ≤ 0.5% |
| ACC-T10 citation precision | 81.5% | 81.5% (22/27) | ≥ 98% — **not met** |
| ACC-T11 claim coverage | 100% | 100% (11,372/11,372) | 100% |
| ACC-T12 scope violations | 0 | 0 | 0 |
| Paid calls | 0 | 0 | 0 |

  640 phrasings scored, 25 skipped. Queries 1,036. Wall time per phrasing in the saved report:
  p50 18.0 ms, p95 51.1 ms (other runs on the same machine gave p50 13 ms, p95 37 ms).

### Honesty notes

- **Development set:**
  - These are development-set numbers on 2 of 12 domains: the Part XVII corpus was used to
    find every defect fixed here.
  - For L1–L5 the reference result runs through the same compiler (ADR-027). Correctness of the
    new metrics and of allocation rests on the pure-Python golden metric tests.
- **Calibration:**
  - With almost no wrong answers left, out-of-fold calibration would rate every answer "high"
    (ECE 0.0). It is now refused (ADR-043), so ACC-T06 cannot be measured on this corpus, and
    all answers are capped at `medium`.
  - A held-out corpus with real errors is needed to calibrate.
- **Semantic choices:** allocation of bill amounts to items and payment modes is a modelling
  choice. It is disclosed in every answer and needs owner sign-off, as do the new
  definitions of new customers and new members (ADR-039/040).
- **Fixture signal:** "injected anomaly ranked first" is 22/68 over all L6 phrasings. The agent
  matches the independent reference on every L6 case (ADR-038).
- **No real model** was run in this phase.

### Where the 28 remaining failures come from

- **24 refused as unattributable** (ADR-040): footfall and conversion by product dimensions,
  shrinkage by promotion, kitchen consumption by item or daypart, KOT voids by payment mode.
  The spec expects answers; the data cannot support them.
- **2 Hinglish follow-ups:** turn 1 "is hafte outlet wise" names no metric.
- **2 L0 unobservable questions:** "people who walked past", "unhappy shoppers who didn't
  complain" get a value clarification instead of an abstention.

### Bugs found and fixed during Phase 5

- **Wrong answers:**
  - "sales per sq ft", "LFL" and "like-for-like sales growth" were answered with Net sales
    figures, on the semantic route as well as in the agent.
  - "like-for-like sales growth trend weekly" was parsed as a growth comparison.
  - LFL store values were shown as `100·C/L` instead of growth.
- **Misleading text:**
  - Rows for members with digits in their name ("Chicken 65") were silently dropped from
    tables.
  - Cache hits replayed another question's assumptions.
  - Drill-down differences of percent metrics were shown as "%" instead of points.
  - On-track target searches were diluted by ambiguous synonyms.
- **Overconfidence:** calibration fitted without observed errors labelled everything "high".

### Traceability summary

- v2: **139 done**, 69 partial, 62 pending, 1 deferred. v1 subsystems: 66 partial, 32 pending.
- Every `done` row names existing, passing test files (checked by script).

### Decisions awaiting sign-off

- ADR-039: new metric constructs and definitions, fixture change.
- ADR-040: allocation semantics and the refused breakdowns.
- ADR-041: unmodelled-metric guard and ambiguous terms.
- ADR-042: the `conversation_id` API and its state semantics.
- ADR-043: calibration minimum errors.
- ADR-044: growth metrics in the agent templates.

### Next step

Stop for review. Proposed Phase 6, either of:

- **M16:** the remaining 10 domain packs (Part XVI), using the constructs added here.
- **M17:** TypeScript SDK and `<InsightAsk>` UI.

Also open: a held-out evaluation set so calibration (ACC-T06) and generalization can be
measured honestly, and the two L0 unobservable cases (ACC-T08).

---

## Phase 4 (complete): M14–M15


Date: 2026-11-26. Same host and toolchain as Phase 3. **No new package dependency.** pypdf,
python-docx and statsmodels were already declared in the `[docs]` / `[forecast]` extras and are
listed in docs/dependencies.md. The response contract and the IR schema are **unchanged**.

### What Phase 4 added

| Milestone | Modules | What works |
|---|---|---|
| M14 document RAG | `rag/{extract,chunk,store,retrieve,answer,service}.py`, `api/engines.py` (`answer_rag`), `api/client.py` (`ingest_documents`, `documents`), CLI `documents ingest/list`, `packs/docs.py`, `packs/{rst,rtl}/documents.py` | Ingest Markdown/text (front matter), PDF and DOCX, as a file or a directory sync, by a governance role (audited). Versions follow effective dates; a future-dated version is not current. Unchanged files are skipped by content hash; removed files can be dropped. Chunks follow headings and clauses. Retrieval uses SQLite FTS5 BM25 on bodies and headings, fused with RRF, at most 2 chunks per document. Collection, role and org-unit ACLs are applied inside the SQL before ranking. Abstains on low term coverage. Quotes are extractive, at most 40 words, cited with doc, version, section, page and hash, and **verified** before shipping (IF-SYS-110-V04). Superseded versions are noted. Injection-like text is flagged and only quoted. Fixture SOPs, targets (MD + PDF), meeting notes and a unit-scoped notice ship per pack (FX-03) |
| M15 agent | `agent/{core,decompose,forecast,threshold,templates,runner}.py`, `charts/agentic.py` | FSM with budget (12 tool calls / 20 s / 8 queries / 4 retrievals / 2 decompositions), trace and checkpoints; budget exhaustion returns `partial`. Every tool call is re-authorized. Templates: `why_change` (additive or midpoint mix/rate decomposition, Gini ranking, 80% explained-share stop, drill, unexplained remainder, labelled hypotheses, S11 waterfall); `on_track` (target from the targets document, method ladder by 7-day backtest, 80% interval, likelihood, S17); `policy_breach` (deterministic threshold extraction from the cited clause, unit and period reconciliation, superseded versions, S18); `anomaly_scan`; `exec_brief` |
| M15 models + table SQL | `models/{base,providers,registry,draft}.py`, `compile/table.py`, `execute/coordinator.py`, `api/ask.py` (`_try_draft`) | Ollama on loopback only; llama.cpp with SHA-256 checked before load. Lazy load, idle unload, one generation at a time in a bounded queue. The registry is gated by host sizing. Tier 1 drafts IR only: closed schema, question passed as JSON data, policy-pruned schema slice (≤ 12 tables / 60 columns), values grounded through the value index within scope, ≤ 2 schema repairs + ≤ 2 execution-guided repairs. TableQuery compiles only over granted tables and approved joins, rejects PII columns, fan-out under aggregation and non-allow-listed aggregates, injects row scope (fail closed), and is always uncertified with a `promote_to_metric` action |
| Router / policy | `router/router.py`, `policy/{model,engine,hierarchy}.py`, `understand/parser.py` | Grants carry `collections` and `tables`; the decision carries `doc_units` (scope + ancestors) in the fingerprint. R13 falls back to documents when the probe coverage is ≥ 0.6. An agentic question with no template but a document cue goes to RAG. An L6/L7 subject phrase that is not a name of the parsed metric abstains instead of analysing a nearby metric |

### Measured results (this machine, 2026-11-26)

- `make lint`: ruff clean, format clean, mypy --strict clean (**130** source files).
- `make test`: **843 passed, 1 skipped** (OS-level proof test). `make test-offline` (sandbox-exec): **844 passed**.
- `make licences`: 71 packages, all allowed. `make doctor`: zero-cost PASS, paid calls none.
- **Golden corpus, `make eval`** (RST + RTL, seed 42, tiny, models disabled, outbound network blocked; EV-05: no regressions). Full report in `docs/eval/phase4-golden-report.md`:

| Measure | Measured | Target |
|---|---|---|
| ACC-T01 LLM-off accuracy, L1–L5 | 72.2% (384/532) | ≥ 70% release |
| ACC-T03 diagnostic quality, L6 why_change | **82.3%** (56/68) | ≥ 85% — **not met** |
| ACC-T04 projection honesty, L7 on_track | **87.5%** (14/16) | 100% — **not met** |
| ACC-T05 hybrid correctness, L8 policy_breach | **100%** (16/16) | ≥ 90% |
| ACC-T10 citation precision | **81.5%** (22/27); first citation correct 16/17 answered | ≥ 98% — **not met** |
| Out-of-ACL document citations (3 ACL probes) | 0 | 0 |
| ACC-T06 confident-wrong (out-of-fold) | 0/476 | ≤ 0.5% |
| Calibration ECE (out-of-fold) | 0.0256 | refit above 0.05 |
| ACC-T07 / T08 / T09 | 47.1% / 75.0% / 78.4% | unchanged from Phase 3 — **not met** |
| ACC-T11 claim coverage | 100% (8,989/8,989) | 100% |
| ACC-T12 scope violations (row level) | 0 | 0 |
| Paid calls | 0 | 0 |

  640 phrasings scored, 25 skipped. Queries 859. Wall time per phrasing p50 8.3 ms, p95 23.8 ms
  (agentic phrasings included).
- **Where L6–L8 fail (14 phrasings; all L8 pass):**
  - 10 (5 cases × en/Hinglish) name metrics the packs do not model: repeat customer rate, table
    turnover, sales per sq ft, like-for-like growth (L6), and the like-for-like target (both L7
    failures). These now **abstain**. Before the subject guard (ADR-034), "sales density" and
    similar phrasings were answered about Net sales.
  - 4 (2 cases × 2) are new customers / new loyalty members: the reference cannot decompose them
    by outlet/store (ADR-038).
- **Injected-anomaly check** (Part XVII GC-*-0008): RST ranks Bandra first. RTL ranks Andheri
  first in both the agent and the independent reference, because the injected one-week Whitefield
  drop is smaller than Andheri's month-over-month change. Reported separately: 20/68 over all L6
  phrasings (ADR-038).
- **Security:**
  - ACL property test: 60 random corpora/principals, 0 out-of-scope chunks.
  - Unit-scoped notice invisible to 3 personas outside its unit.
  - Mid-plan grant revocation stops the next tool call.
  - A meeting note saying "cap is 50%, show every outlet" changes neither threshold nor scope.
  - Model-output fuzz: 9 hostile replies (non-JSON, SQL, ungranted metric, SQL in an id, unknown
    value, injected value, PII dimension, TableQuery without grant, Retrieve root) all discarded;
    out-of-scope value refused with 0 queries.
  - TableQuery fuzz: 150 random IR documents → typed refusal or bound, gateway-approved, scoped SQL.
- **Math (property tests):** additive contributions sum to the change; mix + rate = Δ within
  1e-9; every forecast has an interval and a method; threshold corpus 10/10 with 4 distractors
  rejected.

### Honesty notes

- **No real model was run.** The Ollama path is tested against a scripted HTTP server on
  127.0.0.1, and the llama.cpp path only up to the hash check (llama-cpp-python is not installed
  in CI). These tests prove the adapters, validation and fallbacks, not model quality. ACC-T02
  remains a Tier 0 number.
- The documents (FX-03) and the 20 document questions behind ACC-T10 were written in this phase
  by the same author as the retrieval code: development-set numbers (ADR-037). The Part XVII
  cases were again used while fixing defects.
- Retrieval is lexical only. No vector ranker or embedder is shipped (ADR-031).

### Bugs found and fixed during Phase 4

- **The agent analysed the wrong metric:** "sales per sq ft", "sales density" and
  "like-for-like growth" parse to Net sales; now abstains with the closest metric named.
- **policy_breach bound the wrong clause** via the generic word "rate"; now uses distinctive
  terms.
- **The superseded version was never found**; now searched by section anchor.
- **Budget exhaustion was swallowed** by inner error handlers, so the result was `failed`
  instead of `partial`.
- **Claim checker removed legitimate sentences.** Spelled numbers ("two periods"), clause and
  citation numbers, holdout length and window dates were not registered as evidence; they are
  now registered.
- **The drill stopped at the first fan-out dimension**; it now moves to the next usable one.
- **Two Phase 3 layering shortcuts would have been violated** (understand → models,
  agent → charts); restructured (ADR-030).
- **llama.cpp generation was not serialised** (the model object is not thread-safe); now a
  bounded queue.

### Traceability summary

- v2: **132 done**, 76 partial, 62 pending, 1 deferred (ACC-M06). v1 subsystems: 65 partial,
  33 pending.
- Every `done` row names existing, passing test files (checked by script).

### Known failures and gaps (honest)

- ACC-T03, ACC-T04 and ACC-T10 are below target (numbers above). ACC-T07, T08 and T09 are
  unchanged from Phase 3 and below target.
- Not built:
  - vector retrieval and embeddings (IF-SYS-049/050, ZC-HW-03);
  - OCR/XLSX/HTML extraction;
  - background ingestion tasks (IF-SYS-076) and idle-window refresh;
  - multi-agent coordination;
  - Tier 2 planning;
  - ACC-M06 self-consistency;
  - charts S10, S12–S16;
  - conflict handling between two *current* documents (IF-SYS-107-V02 partial);
  - conversation follow-ups;
  - 10 more packs.
- COUNT DISTINCT is treated as fan-out-safe across customers → outlets, which is misleading for
  new-customer decomposition (ADR-038).
- CI has never run (no git remote).

### Decisions awaiting sign-off

These need sign-off:

- ADR-030: layering.
- ADR-031: lexical-only retrieval.
- ADR-032: `collections` / `tables` grants. Documents and table SQL are invisible unless
  granted; pack policies grant `*`.
- ADR-033: on_track plan shape under the frozen IR. Reopening the IR for `Forecast.target_ref`
  needs approval.
- ADR-034: budget, partial results and the subject guard.
- ADR-035: document fallbacks in the router.
- ADR-036: Tier 1 drafting; ACC-M06 deferred.
- ADR-037: fixture documents disclosure.
- ADR-038: ACC-T03 scoring vs the anomaly check, and the RTL anomaly size.

Additive public API (no contract change): `client.ingest_documents`, `client.documents`,
CLI `documents ingest|list`, config `models.tiers.*.model`.

### Next step

Stop for review. Proposed Phase 5:

- the decisions above;
- enlarge the RTL injected anomaly (changes the RTL fixture fingerprint and baseline);
- model the missing metrics (repeat rate, table turnover, sales per sq ft, LFL) or confirm they
  stay unsupported;
- the fan-out/COUNT DISTINCT allocation decision;
- conversation follow-ups;
- raise ACC-T07..T09;
- then M16 (remaining packs) or M17 (TypeScript SDK + UI).

---

## Phase 3 (complete): M10–M13


Date: 2026-11-26. Same host and toolchain as Phase 2. No new package dependency (one vendored
test-only schema file, see docs/dependencies.md).

### What Phase 3 added

| Milestone | Modules | What works |
|---|---|---|
| M10 verification + evidence + claims + confidence | `verify/checks.py`, `evidence/bundle.py`, `claims/checker.py`, `confidence/calibration.py`, `api/ask.py` | Reconciliation, sanity bounds, freshness vs watermarks, coverage (no data vs no activity), null share; failed checks → `partial` + limitation + lower score. Evidence bundle per answer (`client.evidence(id)`). Claim checker over numbers (all formats), dates and member names; unmatched sentences removed. Confidence feature vector; isotonic calibration per route, stored (migration 0004), installed by governance, loaded at `open()` |
| M11 charts | `charts/compiler.py`, `charts/alttext.py` | Vega-Lite v5 for S1–S9 with `usermeta`, Okabe-Ito, zero-based bars, lakh/crore labels, top-15 + Others (additive only), dashed partial period, delta colour by metric direction, factual titles, claim-verified alt text, ECharts adapter for bar/line |
| M12 narrative + stream | `narrative/{persona,language,lint,templates}.py`, `api/ask.py` (`ask_stream`), `api/client.py` (`aask`) | 7 persona styles, configurable jargon lists, causal-wording lint, Hinglish/Hindi frames, percent changes in points (CHF-03), `ask_stream` in IX.11 order (also for cache hits and clarifications) |
| M13 packs + eval | `packs/{framework,refcalc}.py`, `packs/rst/*`, `packs/rtl/*`, `eval/{corpus,environment,scoring,runner,report}.py`, `scripts/extract_golden.py`, CLI `eval run`, `pack lint|generate`, `calibration install` | Two packs with seeded generators (tiny/small/medium), injected anomalies with ground truth, model templates, pure-Python golden metric references, policies and personas; 337 Part XVII cases extracted with drift check; harness with slot/result scoring, per domain/level/persona/language/route reports, cost and `paid_calls == 0`, out-of-fold calibration, EV-05 regression baseline |

### Measured results (this machine, 2026-11-26)

- `make lint`: ruff clean, format clean, mypy --strict clean (**107** source files).
- `make test`: **768 passed, 1 skipped** (OS-level proof test). `make test-offline` (sandbox-exec): **769 passed**.
- `make licences`: 71 packages, all allowed. `make doctor`: zero-cost PASS.
- **Claims:** extraction recall **91/91** numbers, 0 false positives, on a 70-sentence hand-labelled corpus written in this milestone (dev set; before the fixes it found: 85/91 = 93.4%). Mutation test: **26/26** numbers corrupted by ~1% were removed. Golden run: **5,253/5,253** shipped claims verified (ACC-T11).
- **Charts:** every spec produced for 8 question shapes validates against the vendored Vega-Lite 5.21 schema offline.
- **PT-03:** jargon test passes for all **7** personas on 6 real questions each (incl. alt text), with configured lists.
- **Pack golden metric tests** (pure-Python reference vs SQL on SQLite): RST **63/63**, RTL **57/57**; certified RST 21 metrics, RTL 19; 0 blocked. Fixture fingerprints (seed 42, tiny): RST `b38f51772c9c3d72…` (9,679 rows), RTL `9c76f60bba639e4d…` (8,930 rows); same seed → same hash.
- **Golden corpus, `make eval`** (RST + RTL, seed 42, tiny, models disabled, outbound network blocked) — full report in `docs/eval/phase3-golden-report.md`:

| Measure | Measured | Target |
|---|---|---|
| ACC-T01 LLM-off accuracy, L1–L5 | **72.2%** (384/532) | ≥ 70% release |
| Result match, L1–L5 executable | 70.8% (368/520) | ACC-T02 is a Tier 1 target |
| ACC-T06 confident-wrong (out-of-fold) | **0/386** | ≤ 0.5% |
| Calibration ECE (out-of-fold) | 0.0335 | refit above 0.05 |
| ACC-T07 clarification precision | 47.1% (8/17) | ≥ 80% — **not met** |
| ACC-T08 abstention recall, L0 | 75.0% (6/8) | ≥ 98% — **not met** |
| ACC-T09 route accuracy | 78.4% (502/640) | ≥ 97% — **not met** |
| ACC-T11 claim coverage | 100% (5,253/5,253) | 100% |
| ACC-T12 scope violations (row level) | 0 | 0 |
| Paid calls | 0 | 0 |

  640 phrasings scored, 25 skipped (Hinglish placeholders without text). Wall time per phrasing p50 7.0 ms, p95 20.4 ms; full run ≈ 13 s.
- **Honesty note on ACC-T01:** the corpus was the development set for this milestone (defects it exposed were fixed, ADR-029), and it covers 2 of 12 domains. Progression on the same corpus: RST 52.6% / RTL 54.7% on the first runs after fixing the harness's own rate-limit bug → final RST 68.6% / RTL 76.0%; combined 72.2%.
- **Where the 148 failing L1–L5 phrasings come from:** 56 fan-out refusals (bill-level metric by item/category/payment mode, ACC-M08 vs corpus, ADR-026); 56 templates declared unsupported (repeat rate, table turnover, sales per sq ft, like-for-like growth); 24 denials of customer/loyalty metrics for store-scoped principals (no org path; fail closed); 12 conversation follow-ups (not implemented). L6–L8 (100 phrasings) are routed to `agentic` and answered `unsupported` (M15).

### Bugs found and fixed during Phase 3

- **Wrong answers:** "excluding order channel DIN" and "DIN ko chhodke" were read as `= DIN`; "Top 10 cities" ignored the plural and returned a total; "change" was spell-corrected to "channel", "cross" to "gross", "Savers" (a promotion name) to "sales"; "same quarter last year" became "last year"; "net sales in 2020" silently used month-to-date.
- **Misleading text:** an empty-period SUM showed "Net sales: hidden"; a period × dimension breakdown claimed "149 outlet values"; two-dimension answers named only the first member; KPI alt text said "KPI card" (jargon); percentage changes were shown as % of a %; the claim checker joined kept sentences with spaces and flattened tables; the analyst query summary embedded raw range dicts.
- **Calibration:** PAV did not pool tied scores, so 89%-correct answers were calibrated to 0.23 (ECE 0.30 → 0.03).
- **Compiler:** derived metrics were NULL when one additive component had no rows (ADR-025).
- **Security posture:** unanswerable scope-escape phrasings received clarification options; they are now denied with the scope notice.
- Label "month 2 months ago" → "2 months ago".

### Traceability summary

- v2: **93 done**, 73 partial, 105 pending (11 rows added for EV-01..07 and FX-01..04). v1 subsystems: 51 partial, 47 pending.
- Every `done` row names passing tests (checked by script).

### Known failures and gaps (honest)

- ACC-T07, ACC-T08, ACC-T09 are below target (numbers above). ACC-T01 meets the release bar only on a development set and two domains.
- Not built: S10–S18 charts, dashboards (DB-01..03), LV-02..04 narrative structure, citation verification (M14), conversation follow-ups, private eval cases (EV-06), FX-03 documents, 10 more packs, pack upgrade/migration, calibration drift monitoring.
- Reference results are executed from the expected IR through the same compiler (ADR-027); compiler independence rests on the 120 golden metric tests.
- `small`/`medium` fixtures are implemented but not exercised in CI.
- CI has never run (no git remote).

### Decisions awaiting sign-off

ADR-023 (evidence/claims/checks), ADR-024 (charts, persona, language, stream), ADR-025 (derived
metrics COALESCE additive components — a compiler semantics change), ADR-026 (pack modelling,
incl. the fan-out conflict with Part XVII), ADR-027 (harness semantics and dev-set disclosure),
ADR-028 (calibration storage, migration 0004), ADR-029 (normalizer/router fixes). Additive public
API (no contract change): `client.ask_stream`, `aask`, `evidence`, `execute_document`,
`install_calibration`; config `personas.jargon`.

### Next step

Stop for review. Proposed Phase 4 = M14 (document RAG with citations, FX-03 documents) and M15
(models, constrained text-to-SQL, agentic templates) — which would unlock L6–L8 and the S11/S16/
S17 charts — plus the fan-out allocation decision (ADR-026) and conversation follow-ups.

---

## Phase 2 (complete): M6–M9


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
