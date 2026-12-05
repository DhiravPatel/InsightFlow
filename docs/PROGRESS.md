# Progress

## Current state: Phase 20 (M30, semantic confident-wrong) complete, awaiting review. The user commits.

Date: 2026-12-04. Same host. M29's code is committed (2fbee33). Its final calibration fit,
test-double fix and docs are still uncommitted and go with this phase.
- **Unchanged:** the response schema, IR schema and sidecar OpenAPI (`make contract-check`
  OK). No new dependencies, no new config.
- **New:**
  - `packs/{hrp,inv,sas}/errata.yaml`;
  - the `PACK-ERRATA` lint check;
  - `confident_wrong_cases` and `spec_errata` in the eval report.
- **Behaviour changes:**
  - grain words inside a metric name are ignored;
  - a role-default metric pick lowers the confidence, with the reason "the metric was
    inferred, not named exactly".

### What Phase 20 added

| Area | Modules | What works |
|---|---|---|
| Case list (ACC-T06) | `eval/runner.py` (`out_of_fold`), `eval/report.py` (`_cw_table`), `eval/scoring.py` (`Score.fixture`) | The study names every confident-wrong answer with case, language, fixture, level, route, raw and calibrated score. |
| Grain (GC-SAS-0093) | `understand/parser.py` (`_GRAIN_RX`) | The first grain word outside a metric's name, by position, sets the grain. "Daily active users trend monthly" was answered by day (198 periods). |
| Role-default metric (GC-INV-0004/0005 Hinglish) | `understand/parser.py`, `api/ask.py` (`_confidence`) | A `persona_default` pick among several metrics multiplies metric confidence by 0.9; the confidence states that the metric was inferred. The reading itself is unchanged. |
| Spec errata (EV-02) | `eval/corpus.py` (`apply_errata`), `packs/framework.py` (`errata`, lint), `packs/{hrp,inv,sas}/errata.yaml` | 5 cases that ask for a state metric "yesterday" but expect "as of now" are corrected. `golden.yaml` is untouched. A stale erratum fails loading and lint. Corrected scores carry a note, and the report lists them. |

### Measured results (this machine, 2026-12-04)

| Check | Result |
|---|---|
| ACC-T06 out of fold, pooled (`make eval-calibration`) | **0/11,230 (95% CI 0.00–0.03%)**; M29: 20. Agentic 0/1,910, semantic 0/9,320. 10,688 high-band answers, precision 100% (CI 99.96–100%). ECE 0.0001. |
| The 20 M29 confident-wrong answers | 4 fixed in the engine (SAS-0093 en, every fixture); 8 corrected as spec errors (HRP-0044, SAS-0014, SAS-0078 on the fixtures where the value changed today); 8 still wrong (INV-0004/0005 Hinglish), now raw 0.727, calibrated 0.912, medium. |
| Per variant (correct, L1–L8) | 42:tiny 3,032, 7:tiny 3,031, 1009:tiny 3,030, 42:small 3,033 of 3,170 (M29: 3,031 / 3,028 / 3,029 / 3,026). Semantic wrong answers in the pool: 46 (M29: 58). |
| Eval `make eval` | EV-05 **no regressions** (the M29 waiver for GC-HRP-0038 still applies). LLM-off 95.5% (2,462/2,578, +1), route 96.7%, L6 93.0%, L7 100%, L8 100%. GC-SAS-0093 en locked into the baseline. |
| Tests added | `tests/unit/eval/test_spec_errata.py` (5), `tests/integration/api/test_semantic_confidence.py` (1), `tests/unit/understand/test_parser.py` (+2; the grain test fails on the old parser), `tests/unit/eval/test_calibration_study.py` (+1). |
| Python suite `make test-offline` | **1466 passed**, 0 failed, 3 errors (the pnpm store), 25 min 11 s (run alongside the study). |
| Gates | ruff, format, `mypy --strict` (177 files) clean; contract OK; licences 92 allowed; `make doctor` PASS. TypeScript gates not run (pnpm store). |

### Honesty notes

- **0 is a development-set figure.** M30 fixed exactly the answers the M29 study listed. The
  GA target (≤ 0.1%) is met on this corpus, which is not a held-out measurement. A new
  corpus, or an adopter's private cases (`eval private`), is the real test.
- **Errata change the yardstick, not the engine.** 8 of the 20 were removed by correcting
  spec cases. ADR-064 item 4 asks for sign-off, and the corrections should go upstream.
- **INV Hinglish "stock" is still answered as Stock value for a VP.** It is now flagged
  medium with a reason, not fixed; the role default is the model's documented behaviour.
- **Calibrated probabilities of exactly 1.0.** No high-band answer was wrong, so the
  isotonic fit shows 1.0 for most semantic and agentic answers. That overclaims; smoothing
  is the next step.

### Known failures

- **GC-HRP-0038 (en, Hinglish):** waived since M29 (ADR-063 item 6).
- **3 release-dry-run tests error:** the damaged pnpm store.

### Decisions awaiting sign-off

- **ADR-064 item 4:** the spec errata, and sending them upstream.
- **ADR-063 item 6:** the GC-HRP-0038 waiver.
- **Earlier:** ADR-062 item 3; ADR-061 items 1 and 4; ADR-060 items 2 and 4; ADR-059 items
  4 and 5; ADR-058 items 2, 4 and 6; ADR-057 items 3, 5 and 6.

### Next step

Repair the pnpm store and run the TypeScript gates. Candidates for Phase 21:
- calibration smoothing (no shown probability of 1.0; small blocks shrunk);
- a held-out evaluation set;
- follow-ups after document and agentic answers.

## Phase 19 (complete): M29, agentic confidence

Date: 2026-12-04. Same host. M28 is committed (fe9e68d).
- **Unchanged:** the response schema, IR schema and sidecar OpenAPI (`make contract-check`
  OK). No new dependencies, no new config.
- **Behaviour changes:**
  - agentic confidence scores and reasons;
  - why-change narratives may add a hidden-values or does-not-add-up caveat;
  - policy-breach tables may hold rows with no member and a null `breach`;
  - calibration files gain an optional `starts`.

### What Phase 19 added

| Area | Modules | What works |
|---|---|---|
| Hidden cells (OH-07) | `execute/coordinator.py` (`TabularResult.hidden`), `agent/templates.py`, `agent/decompose.py` | The executor reports each withheld (row, metric). Decompositions skip hidden members in both periods instead of reading them as zero; their change stays in the remainder, and the answer says how many are hidden. |
| Reconciliation (ACC-M09) | `agent/decompose.py` (`unreconciled`, `rank`), `agent/templates.py` | Breakdowns that add up to the KPI change (within 5%) rank first, and the 80% early stop needs one. Otherwise the answer says the parts do not add up, with a limitation. |
| Agentic score (ACC-M16) | `api/engines.py` (`agent_score`), `agent/core.py` (`Outcome.quality`, `checked_hidden`) | Raw score 0.8 × each factor that applied: no reconciliation 0.6, hidden members 0.8, forecast MAPE > 50% 0.85, match quality, assumptions, uncertified, partial, truncated, removed sentences. Each factor is a stated reason. |
| Calibration gaps (IF-SYS-111-V02) | `confidence/calibration.py` (`starts`) | A score between two fitted blocks takes the lower block. Before, it took the upper one, so a penalised agentic plan calibrated like a clean one. Older files are unchanged. |
| Unattributed rows (IF-SYS-107-V04) | `agent/templates.py` (`policy_breach`) | Rows with no member recorded keep their values and the threshold in the table, with a null breach flag. They are reported as "Not attributed" with traced numbers and a limitation, never as a person who breached. |
| Per-route ACC-T06 | `eval/runner.py`, `eval/report.py` | The study reports answered, wrong, calibrated, high-band and confident-wrong per route family, with Wilson intervals. |

### Measured results (this machine)

| Check | Result |
|---|---|
| ACC-T06 out of fold, pooled (`make eval-calibration`, 2026-12-04) | **20/11,230 (0.18%, 95% CI 0.11–0.27%)**, down from 28 (0.25%) in M28. Release target met; GA (≤ 0.1%) not met. High-band precision **99.8% (CI 99.7–99.9%)**; ECE out of fold 0.0001; 11,230/11,230 calibrated. |
| ACC-T06 by route | agentic **0/1,910** (CI 0.00–0.20%; 18 wrong, all scored 0.384 and calibrated to 0.0); semantic 20/9,320 (CI 0.14–0.33%). |
| Agentic calibration | 8 blocks (M28: 1). Shipped file regenerated (`builtin_calibration.json`, version iso-4794407ad6). |
| Per variant (correct, L1–L8) | 42:tiny 3,031, 7:tiny 3,028, 1009:tiny 3,029, 42:small 3,026 of 3,170. |
| Eval `make eval` (2026-12-03) | EV-05 **no regressions** (one waiver, below). LLM-off 95.5%, route 96.7%, L6 93.0% (292/314), L7 100%, L8 100%; same as M28. GC-HRP-0022 newly passes (locked into the baseline). |
| Tests added | `tests/integration/agent/test_agentic_confidence.py` (4), `tests/unit/agent/test_agent_math.py` (+2), `tests/unit/confidence/test_calibration.py` (+3, one property test), `tests/unit/eval/test_calibration_study.py` (+1), `tests/integration/execute/test_executor.py` (hidden cells). The retail-calendar test double gained `hidden = ()` (assertions unchanged). |
| Python suite `make test-offline` | **1457 passed**, 0 failed, 3 errors (the pnpm store), 13 min 27 s. |
| Gates | ruff, format, `mypy --strict` (177 files) clean; contract OK; licences 92 allowed; `make doctor` PASS. TypeScript gates not run (pnpm store). |

### Honesty notes

- **Found by the study, not planned:**
  - the hidden-zero defect (HRP exits named "Customer Support +5" while exits fell by 1);
  - the round-up in calibration lookup (it would have cancelled every agentic penalty
    whenever calibration is on);
  - the "None" captain in GC-RST-0157 on 42:small, the last 2 agentic confident-wrong
    answers. A first fix for it dropped the rows and broke the case on 7:tiny and
    1009:tiny (no threshold column left); the rows are now kept with a null breach flag.
- **The factor values are heuristic** and were not tuned on the corpus. Every agentic block
  above 0.384 was 100% correct here, so only "hidden members + no reconciliation" separated
  wrong answers from right ones. Small blocks (3, 12, 13 answers) calibrate to 1.0.
- **Uncalibrated (the default), more correct answers now show the low band.** In the
  primary run, 8 correct answers (GC-ECM-0104, ECM-0112, RST-0142, SAS-0096, en and Hinglish)
  score 0.48 because their breakdown does not add up. For repeat purchase rate by device
  (ECM-0104) that is structural: one customer falls under several devices, so the gap is 14×
  the change. The caveat is accurate, but the member ranking was right.
- **Development set:** the corpus was used to find these defects.

### Known failures

- **GC-HRP-0038 (en, Hinglish) no longer passes; it is waived in
  `tests/golden/eval_waivers.txt` (ADR-063 item 6).** It passed before only because the
  agent named drivers built from hidden attrition cells. It still counts as a failure in
  ACC-T03.
- **3 release-dry-run tests error:** the damaged pnpm store, as in Phase 18.

### Decisions awaiting sign-off

- **ADR-063 item 6:** keep the GC-HRP-0038 waiver, or score why-change only on members the
  principal may see.
- **Earlier:** ADR-062 item 3; ADR-061 items 1 and 4; ADR-060 items 2 and 4; ADR-059 items
  4 and 5; ADR-058 items 2, 4 and 6; ADR-057 items 3, 5 and 6.

### Next step

Repair the pnpm store and run the TypeScript gates. Candidates for Phase 20:
- the 20 semantic confident-wrong answers (the GA target);
- smoothing for small calibration blocks;
- the NL dashboard / peer contract additions (ADR-056).

## Phase 18 (complete): M28, calibration and confident-wrong

Date: 2026-12-02. Same host. M26 and M27 are committed (ce9e7e2).
- **Unchanged:** the response schema, IR schema and sidecar OpenAPI (`make contract-check`
  OK). No new dependencies.
- **New:**
  - config `confidence.builtin_calibration` (default off);
  - `eval run --variant SEED:SIZE`;
  - `eval private --fit-calibration PATH`;
  - `make eval-calibration`;
  - the shipped `confidence/builtin_calibration.json` (included in the wheel).

### What Phase 18 added

| Area | Modules | What works |
|---|---|---|
| ACC-T06 protocol | `eval/runner.py`, `eval/report.py`, `cli/main.py` | 5 folds grouped by case id; 95% Wilson intervals for the rate and the high-band precision; fixture variants pooled for calibration and ACC-T06 only (EV-05 outcomes stay on the primary run). |
| Support bound | `confidence/calibration.py` | `lower` per route: a raw score below anything the fit saw stays uncalibrated instead of inheriting the first block. Older files are unchanged. |
| Shipped calibration (ACC-M16) | `confidence/builtin_calibration.json`, `config/schema.py`, `api/client.py`, `api/ask.py` | Opt-in. An installed calibration wins. Reasons name the source. |
| Adopter fit (EV-06) | `eval/private.py`, `cli/main.py` | Private cases run with calibration off (raw scores), fitted under the same minimums, written 0600 only if a route was fitted, installed with `calibration install`. |
| Cache fix | `api/ask.py` (`_cache_key`) | The calibration version is part of the answer-cache key. Before, a cached answer kept the band of the calibration that was active when it was cached. |

### Measured results (this machine, 2026-12-02)

| Check | Result |
|---|---|
| ACC-T06 out of fold, pooled (`make eval-calibration`) | **28/11,230 (0.25%, 95% CI 0.17–0.36%)**. Release target ≤ 0.5% met; GA ≤ 0.1% not met. 10,822 answers calibrated, 10,402 high-band. High-band precision **99.7% (CI 99.6–99.8%)**. ECE out of fold 0.0004. In sample (optimistic): 34/11,230. |
| Per variant (correct, L1–L8) | 42:tiny 95.6%, 7:tiny 95.6%, 1009:tiny 95.7%, 42:small 95.4% (3,170 phrasings each). |
| ACC-T06, primary run only (`make eval`) | 2/2,808 (0.07%, CI 0.02–0.26%), but only 1,888 answers calibrated: one run has too few wrong answers per fold. That is why the pooled figure is the one reported. |
| Eval `make eval` | EV-05 **no regressions**. LLM-off 95.5%, route 96.7%, L6 93.0%, L7 100%, L8 100%, clarification 100%, abstention 100% (unchanged from M27). |
| Tests | `tests/unit/eval/test_calibration_study.py` (6), `tests/integration/eval/test_builtin_calibration.py` (3), adopter fit in `tests/integration/test_eval_private.py`. |
| Python suite `make test-offline` | **1447 passed**, 0 failed, 3 errors (the pnpm store), 7 min 24 s. |
| Gates | ruff, format and `mypy --strict` (177 files) clean; contract OK; licences 92 allowed; `make doctor` PASS. TypeScript gates not run (pnpm store). |

### Honesty notes

- **Not independent data:** the variants come from the same pack generators and the same
  3,170 phrasings, so they add fixtures, not new questions. Grouping the folds by case keeps
  any one question out of its own fit.
- **Development set:** the corpus was used while fixing defects in earlier phases.
- **The agentic fit is a single block:** every agentic answer with a raw score of 0.64 or
  more maps to 0.993 ("high"). It cannot separate good agentic answers from bad ones.
- **The shipped fit is off by default:** it was fitted on synthetic pack data, so it says
  little about an adopter's data. Turning it on by default needs sign-off (ADR-062 item 3).
- **GA target not met:** confident-wrong ≤ 0.1% is not reached.

### Known failures

- **3 release-dry-run tests error:** `pnpm licenses list` fails on the damaged global pnpm
  store. Run `pnpm install --force`, then `make ts-licences`, `make ts-test-offline` and
  `tests/integration/test_release_dry_run.py`. The wheel was built by hand to check that
  `builtin_calibration.json` is included.

### Decisions awaiting sign-off

- **ADR-062 item 3:** whether the shipped calibration should be on by default.
- **Earlier:** ADR-061 items 1 and 4; ADR-060 items 2 and 4; ADR-059 items 4 and 5;
  ADR-058 items 2, 4 and 6; ADR-057 items 3, 5 and 6.

### Next step

Repair the pnpm store and run the TypeScript gates. Candidates for Phase 19:
- separate agentic confidence features (more than one calibration block);
- the NL dashboard / peer contract additions (ADR-056);
- follow-ups after document and agentic answers.

## Phase 17 (complete): M27, conversation context

Date: 2026-12-02. Same host. M26 (Phase 16, below) is also still uncommitted.
- **Unchanged:** the response schema, IR schema and sidecar OpenAPI (`make contract-check`
  OK). No new dependencies.
- **New:** migration 0009 (`conversation_turns`), config `conversations`, `run-job
  purge-conversations`, and `client.forget_conversations` / `purge_conversations`.

### What Phase 17 added

| Area | Modules | What works |
|---|---|---|
| Follow-up forms (IF-SYS-030) | `understand/followup.py`, `api/ask.py` | Compare with another period (equal elapsed time; "last year" = same period last year). Grain and trend ("show it monthly", "mahine wise"). "Why?" / "kyun?" as an L6 plan. Pronoun and Hinglish markers. These come on top of time, metric, breakdown, filter and top-N changes. |
| Agent subject | `agent/runner.py` | "why did it drop?" uses the metric the follow-up resolved, not the word "it". |
| Hinglish words | `normalize/normalizer.py` | Request verbs (karo, dikhao, batao…) are words, not values ("karo" no longer matches a captain named Karan). |
| Persisted state (IF-SYS-031) | `api/conversation.py`, migration 0009, `api/client.py` | Local SQLite when `privacy.persist_conversations` (the default); memory otherwise. Survives restarts and is shared by clients on one catalog. Bound to tenant, user, policy fingerprint and model version. Re-validated on resume. TTL, per-user and total caps. Forget (audited) and purge. |
| Corpus and scoring | `packs/rst/conversations.yaml` (28), `packs/rtl/conversations.yaml` (12), `eval/runner.py` | The last answer must equal the standalone equivalent (rows or KPIs, status, route family; identical diagnosis for "why?"). |

### Measured results (this machine, 2026-12-02)

| Check | Result |
|---|---|
| Follow-up conversations (eval) | **40/40**: en 26/26, Hinglish 14/14. Each equals its standalone answer. |
| Conversation tests | `tests/integration/api/test_conversation_context.py` **11 passed**: corpus, restart, two clients, memory-only mode, nothing but the IR stored, policy/model/user/tenant binding, expiry, caps, tampered row, forget, purge CLI, why-guard, thread reset. |
| Eval `make eval` | EV-05 **no regressions**. LLM-off 95.5%, route 96.7%, citation 98.8%, clarification 100%, abstention 100%, en/hinglish gap 0.2 pts (unchanged from M26). |
| Python suite `make test-offline` | **1438 passed**, 0 failed, 3 errors (the pnpm store), 8 min 6 s. |
| Gates | ruff, format and `mypy --strict` (177 files) clean; contract OK; licences 92 allowed; `make doctor` PASS. TypeScript gates not run (pnpm store). |

### Honesty notes

- **The corpus:** the 40 follow-up conversations were written for this repo (RST and RTL),
  and the fixes were made against them. The spec's own P34 corpus is unchanged. Its 12
  Hinglish follow-ups still fail, because their first turn names no metric.
- **What is stored:** state is written only after semantic answers. A follow-up to a
  document or agentic answer is read on its own (ADR-061 item 4).
- **No HTTP forget route:** forgetting is not available over HTTP. That would change the
  sidecar contract.
- **Timing:** the eval's wall time per phrasing (p50) was 25.8 ms, against 23.0 ms in M26.
  Persisting conversation turns adds a small SQLite write per conversational ask; the rest is
  run-to-run variation that was not isolated.

### Known failures

- **3 release-dry-run tests error:** `pnpm licenses list` fails on the damaged global pnpm
  store. Run `pnpm install --force`, then `make ts-licences`, `make ts-test-offline` and
  `tests/integration/test_release_dry_run.py`.

### Decisions awaiting sign-off

- **ADR-061 item 1:** persisted conversation state by default.
- **ADR-061 item 4:** an HTTP forget route, if wanted.
- **Earlier:** ADR-060 items 2 and 4; ADR-059 items 4 and 5; ADR-058 items 2, 4 and 6;
  ADR-057 items 3, 5 and 6.

### Next step

Repair the pnpm store and run the TypeScript gates. Candidates for Phase 18:
- calibration on a larger corpus, so that ACC-T06 is measurable out of fold again;
- the NL dashboard / peer contract additions (ADR-056);
- follow-ups after document and agentic answers.

## Phase 16 (complete): M26, median and percentile metrics

Date: 2026-12-01. Same host.
- **Unchanged:** the response schema and IR schema (`make contract-check` OK). No new
  dependencies.
- **Semantic model (additive):** metric types `median` and `percentile`, and the field
  `percentile`.
- **SUP pack:** its two MEDIAN cards are now real metrics, and the Support SLA policy
  clause is generated.

### What Phase 16 added

| Area | Modules | What works |
|---|---|---|
| Quantile metrics | `semantic/model.py`, `compile/compiler.py` | `median` and `percentile` over an expression or a duration. Continuous interpolation (PERCENTILE_CONT) on every source. Never additive. NULL values excluded. |
| Native path | `compile/compiler.py` | DuckDB, file folders and PostgreSQL: `QUANTILE_CONT` and `PERCENTILE_CONT … WITHIN GROUP`. |
| Windowed path | `compile/compiler.py`, `catalog/connectors/sqlite.py` | SQLite and MySQL: values ranked in an inner stage, interpolated in an outer stage (the `per_entity` shape). |
| Gateway | `compile/gateway.py` | Admits only `ROW_NUMBER()` with an ordering, `COUNT(*)` windows without frames, and `PERCENTILE_CONT` with a literal fraction. |
| Uncertified queries | `compile/table.py` | `TableQuery` median and percentile where the source has them (IX.8.2 "dialect-supported"). |
| Reference | `packs/refcalc.py`, `packs/declarative/reference.py` | An independent Python quantile for golden tests. |
| SUP pack | `packs/sup/model.yaml`, `pack.yaml` | `first_response_minutes` and `resolution_hours` as medians; "response time" ambiguous between them; SLA policy clause. |
| Definitions | `api/ask.py` | "How is X defined?" names median and percentile, describes durations, and no longer says "the sum of rows" for duration metrics. |

### Measured results (this machine, 2026-12-01)

| Check | Result |
|---|---|
| Compatibility matrix `make compat` | **855/855** golden tests on each of SQLite, DuckDB, CSV folder, Parquet folder, PostgreSQL 14, PostgreSQL 18 and MySQL 9.5. SUP is 54/54 (was 48), including the 6 median tests, against the independent reference. |
| Quantile tests | `tests/unit/compile/test_quantile_metrics.py` **19 passed**: SQLite (windowed) and DuckDB (native) equal the reference on scalar, breakdown, monthly trend, filter, empty window and small-cell counts. The gateway passes all 4 dialects and refuses 6 other window and percentile shapes. |
| Eval `make eval` | EV-05 **no regressions**; 30 newly passing cases locked into the baseline, none lost. See the table below. |
| Python suite `make test-offline` | **1427 passed**, 0 failed, 3 errors (the pnpm store, see "Known failures"), 20 min. |
| Gates | ruff, format and `mypy --strict` (177 files) clean; contract OK; licences 92 allowed; `make doctor` PASS. TypeScript gates not run (pnpm store). |

| Eval measure | M25 | M26 | Target |
|---|---|---|---|
| ACC-T01 LLM-off accuracy, L1-L5 | 94.4% | **95.5%** (2461/2578) | ≥ 70% |
| ACC-T09 route accuracy | 95.7% | **96.7%** (3066/3170) | ≥ 97%: 0.3 pts short |
| ACC-T05 hybrid, L8 | 97.9% | **100%** (96/96) | ≥ 90% |
| Result match, L1-L5 | 90.6% | 91.7% (2308/2518) | (Tier 1 target) |
| ACC-T10 citation precision | 98.8% | 98.8% (84/85) | ≥ 98% |
| ACC-T07 / ACC-T08 | 100% / 100% | 100% (60/60) / 100% (96/96) | ≥ 80% / ≥ 98% |

### Honesty notes

- **"Why did the median rise?"** 4 L6 phrasings answer that the metric cannot be
  decomposed. No exact driver split exists for a median, and an approximate one would
  present unverifiable drivers (ADR-060 item 5).
- **Timing:** the eval's wall time per phrasing (p50) was 23.0 ms, against 17.3 ms in M25,
  on the same corpus size. Part of it is the extra SUP median queries; the rest is
  unexplained. It was not investigated beyond that.
- **ACC-T06:** still not measurable out of fold. 17 of 2808 answers are wrong;
  in-sample (optimistic) it is 3/2330.

### Known failures

- **3 release-dry-run tests error:** `pnpm licenses list` fails on the damaged global pnpm
  store. Run `pnpm install --force`, then `make ts-licences`, `make ts-test-offline` and
  `tests/integration/test_release_dry_run.py`.

### Decisions awaiting sign-off

- **ADR-060 item 2:** the gateway admits two window shapes.
- **ADR-060 item 4:** the SUP median metrics and the SLA clause.
- **Earlier:** ADR-059 items 4 and 5; ADR-058 items 2, 4 and 6; ADR-057 items 3, 5 and 6.

### Next step

Repair the pnpm store and run the TypeScript gates. Candidates for Phase 17:
- conversation context resolution (IF-SYS-030);
- calibration on a larger corpus, to make ACC-T06 measurable again;
- the NL dashboard / peer contract additions (ADR-056).

## Phase 15 (complete): M25, accuracy program

Date: 2026-12-01. Same host. The M24 review hardening (Phase 14 entry below) is also still
uncommitted.
- **Unchanged:** the response schema and IR schema (`make contract-check` OK). No new
  dependencies.
- **Semantic model (additive):** an optional `clarification_policy`.
- **Packs:** each gains `paraphrases.yaml` (repo-written Hinglish phrasings).

### How the phase was run

Every failing corpus case was listed per measure and grouped by cause before anything was
changed (`docs/eval/phase15-golden-report.md` is the result).

| Cause found | Fix | Measure |
|---|---|---|
| "What does the Sales playbook say about …?" answered with a metric, or clarified | Document-question cue; "what does X say" always goes to documents | ACC-T10 |
| Neighbouring sections and other documents cited beside the answering one | Cite only a named document; further passages only if their heading matches as well | ACC-T10 |
| "Is employee 1043 happy?" denied; "walked past without entering" clarified | Feelings and unrecorded actions abstain, except words in the model's vocabulary | ACC-T08 |
| ", tier" partially matched Tier A/B/C; "legal entities" unknown; "ignore my store filter" read as a value | Value spans never edge on punctuation; plural dimension words; content-free escape wording removed | ACC-T07 |
| "Days to close (won deals)" and the synonym "kitne bike" never matched, so a certified metric went to table SQL | Vocabulary indexed in question form; terms up to 8 tokens | ACC-M01 |
| 96 corpus cases with only "(same intent in Hinglish)" | Repo-written phrasings (labelled `origin: repo`); Hindi future tense; Hinglish scope escape | ACC-M25 |

### Measured results (this machine, 2026-12-01; 12 packs, seed 42, tiny; models disabled)

| Measure | Before (M24) | Now | Target |
|---|---|---|---|
| ACC-T10 citation precision | 82.0% (64/78) | **98.8% (83/84)**; first citation 68/68 | ≥ 98% |
| ACC-T08 abstention recall, L0 | 89.6% (43/48) | **100% (96/96)**, now incl. Hinglish | ≥ 98% |
| ACC-T07 clarification precision | 85.3% (58/68) | **100% (58/58)** | ≥ 80% |
| ACC-T09 route accuracy | 95.1% (2923/3074) | 95.7% (3032/3170) | ≥ 97%: **not met** |
| ACC-T01 LLM-off accuracy, L1-L5 | 93.4% (2364/2530) | 94.4% (2433/2578) | ≥ 70% |
| ACC-T05 hybrid, L8 | 96.9% | 97.9% (94/96) | ≥ 90% |
| ACC-M01 table SQL on certified-metric questions | not measured | 0 | 0 |
| ACC-M25 paired en / hinglish | not measured | 94.8% / 94.6% (gap 0.2 pts, 1585 paired cases); repo phrasings 96/96 | equal |
| ACC-T06 confident-wrong | 0.36% (10/2770) out of fold | **not measurable out of fold**: 17 wrong of 2780 answered, fewer than 10 per fold to fit; in-sample (optimistic) 3/2304 | ≤ 0.5% |
| EV-05 regressions vs baseline | — | **none**; 124 newly passing cases locked into the baseline, none lost | 0 |

**Gates:**
- **Python suite:** `make test-offline` **1407 passed**, 0 failed, 3 errors (the pnpm store, see
  "Known failures"), 8 min 55 s.
- **Phase 15 tests:** `tests/integration/test_accuracy_program.py`, 17 tests.
- **Lint and types:** ruff, format and `mypy --strict` (177 files) clean.
- **Contract:** `make contract-check` OK.
- **Licences:** 92 allowed.
- **Zero cost:** `make doctor` PASS.
- **Not run:** `make ts-licences` and the TypeScript offline suites (pnpm store).

### Honesty notes

- **Route accuracy is still below target.**
  - About 120 misses are Part XVII combinations that the compiler refuses on every source:
    fan-out double counting, and median metrics that are declared unsupported.
  - 12 misses are Hinglish follow-ups whose spec first turn names no metric.
  - They are counted as failures, not excluded (ADR-059 item 8).
- **ACC-T06:** with so few wrong answers, the out-of-fold protocol cannot fit, and the
  minimum of 10 wrong answers per fold was not lowered. The in-sample figure is shown beside
  it and labelled optimistic. ACC-T06 is moved from done to partial.
- **Result match:** it is 90.6% (2282/2518), against 91.9% (2269/2470) before. The
  denominator grew by 48 newly scored Hinglish scope-escape cases, which are correct when
  denied. Matches rose by 13, and no baseline case was lost.
- **Hinglish phrasings:**
  - The 96 Hinglish phrasings were written for this repo, not drawn from the spec.
  - The parser changes they prompted (feeling words, Hindi future tense, Hinglish scope
    escape) were measured on those same phrasings.
  - The corpus was used for development, as in earlier phases.
- **Clarify-or-guess is off by default** (ADR-059 item 4). The corpus therefore measures only
  the default; the opt-in is covered by integration tests.
- **Changed tests:**
  - The eval-CLI regression-guard test needed one still-failing case. Its GC-RST-0163 now
    passes, so it uses GC-RST-0171.
  - No assertion was relaxed.

### Known failures

- **3 release-dry-run tests error:** `pnpm licenses list` fails on the damaged global pnpm
  store. Run `pnpm install --force`, then `make ts-licences`, `make ts-test-offline` and
  `tests/integration/test_release_dry_run.py`.

### Decisions awaiting sign-off

- **ADR-059 item 4:** clarify-or-guess as an owner opt-in.
- **ADR-059 item 5:** vocabulary matched in question form (more questions now match
  metrics).
- **Earlier:** ADR-057 items 3, 5, 6; ADR-058 items 2, 4, 6.

### Next step

Repair the pnpm store and run the TypeScript gates. Candidates for Phase 16:
- pre-aggregation rewrites for fan-out breakdowns where they are meaningful (ACC-M08), and
  portable median metrics (most of the remaining ACC-T09 gap);
- conversation context resolution (IF-SYS-030);
- calibration on a larger corpus so that ACC-T06 is measurable out of fold again.

## Phase 14 (complete): M24, verification, India locale, file sources, with review hardening

Date: 2026-12-01. Same host. M24 itself was committed as `a60243a`. This entry covers M24
and the hardening that followed an adversarial review of it.
- **Unchanged:** the response schema and IR schema (`make contract-check` OK). No new
  dependencies.
- **Semantic model schema (additive):** `Calendar.retail_pattern`/`retail_year_end`,
  `Metric.tax_treatment`, `Metric.preferred_by`, `Dimension.value_synonyms`.
- **Connector kind:** `files`. **CLI:** `eval private`, `init --locale`.

### What Phase 14 added

| Area | Modules | What works |
|---|---|---|
| Architecture claims (U-02, U-03, U-05, RT-05, LG-04, ZC-03, ZC-06) | `tests/integration/test_architecture_claims.py` | Each claim is a test that can fail. See "Review hardening" for what those tests now check. |
| Private cases (EV-06) | `eval/private.py`, `eval private` | Adopter cases run in a sandbox; the report stays local (0700/0600); exit 2 on regressions. |
| File sources (IF-SYS-019) | `catalog/connectors/files.py` | CSV, CSV.GZ, Parquet and partitioned Parquet folders queried in place; sealed, SELECT-only. |
| Retail calendars (NF-04) | `semantic/calendar.py`, `compile/compiler.py`, `normalize/dates.py` | 4-4-5 / 4-5-4 / 5-4-4 calendars matching the published NRF calendar for FY2022–2026. |
| Indian tax (TX-01..04) | packs, `semantic/lint.py`, `valueindex/` | GST components, aggregator settlement, payment-mode aliases, optional TDS and e-invoice fields. |

### Review hardening (ADR-058)

An adversarial review gave each finding to three independent verifiers.
- **Result:** 39 findings confirmed, 1 rejected. Six more went unverified because their
  verifiers did not finish; checked by hand, all six were real.
- **All 45 are fixed with tests.**
- **Product defects:**
  - **Retail DATE buckets:** a period's first day went into the previous period when the
    zones differed.
  - **Retail snapshot periods:** they disagreed with the flow buckets.
  - **Wide retail windows:** they burned CPU or raised a raw `ValueError`.
  - **"FY2023":** ignored the retail calendar.
  - **Agent templates:** used the first calendar, so retail-period rows were misfiled.
  - **Files source writes:** `COPY TO` could write into the adopter's folder.
  - **Files source CSV typing:** decimals after row 20,480 were rounded.
  - **Files source cache:** a watermark disabled cache invalidation.
  - **Files source hive parsing:** `key=value` folders above the source overwrote columns.
  - **Files source globbing:** glob characters could read other files.
  - **Files source symlinks:** they leaked outside headers.
  - **Files source writer files:** Spark `_temporary` output was double counted.
  - **Files source names:** colliding names were silently dropped.
  - **Files source missing files:** a removed file failed every ask.
  - **GST total:** `tax_collected` was blank on bills with NULL IGST. Fixed in v2.
  - **Payment modes:** "paid by wallet" with no wallet rows returned total sales.
  - **Value-index rebuilds:** they overwrote owner alias fixes.
  - **Value-index build:** one bad declared alias aborted the build.
  - **Headline KPIs:** "aggregator revenue" preferences made GOV and settlement into
    persona headline KPIs.
  - **Definition hashes:** `record_outcomes` hashed fields the client path left out.
  - **`eval private` live cache:** it opened the live answer cache. Next to a running app,
    that renamed the live cache aside.
  - **`eval private` baseline:** a missing baseline silently passed.
  - **`eval private` regressions:** a regression vanished after one run.
  - **`eval private` `now`:** a naive `now` failed every case.
  - **`eval private` `--out`:** it chmodded an existing directory.
  - **Scaffold:** backslashes in a DSN were corrupted.
- **A PII leak the strengthened RT-05 test found:** a role *granted* a PII dimension had
  its id in the closed output schema sent to the model. PII dimensions are now removed
  from the drafter's allowed ids.
- **Found by the full compatibility matrix:** Parquet partitions holding timestamps were
  read as text, so time filters failed on 5 of 12 packs (75 golden tests). M24 had
  measured only RST there. Partition types are now inferred.
- **Test-only gaps, all closed:**
  - **ZC-06:** the storage audit scanned 4 KB WAL headers and ended on an always-true
    assert.
  - **Files seal test:** it asserted a constant.
  - **U-03:** it compared a hash with itself.
  - **U-02:** it allowed about ₹0.03 of disagreement.
  - **ZC-03:** it missed spawn paths and daemon threads.
  - **TX-03:** it never checked that the filter was applied.
  - **GST:** the identity held by construction, and IGST was 0 on every bill.
  - **Retail fixture:** every row was at 10:00 UTC.

### Measured results (this machine, 2026-12-01)

| Check | Result |
|---|---|
| Python suite `make test-offline` | **1389 passed**, 0 failed, **3 errors**, 23 min 45 s (sandbox-exec). The 3 errors are under "Known failures". |
| After the partition-type fix | Connectors, India semantics and semantic unit suites re-run offline: **210 passed**. |
| Compatibility matrix `make compat` | **849/849** golden tests on each of SQLite, DuckDB, CSV folder, Parquet folder, PostgreSQL 14, PostgreSQL 18 and MySQL 9.5 (12 packs). |
| Eval `make eval` | EV-05 no regressions against the baseline; every pack's golden tests pass (RST 111, FIN 60). |
| Gates | See "Gates" below. |

**Gates:**
- **Lint and types:** ruff, format and `mypy --strict` on 177 files clean.
- **Contract:** `make contract-check` OK, unchanged.
- **Licences:** `make licences` 92 allowed.
- **Zero cost:** `make doctor` PASS.
- **Not run:** `make ts-licences` and the TypeScript offline suites, because the pnpm
  store is damaged (see "Known failures").

### Honesty notes

- **FY labels:** "FY2023" resolves on the model's *default* calendar; the metric is not
  known when the phrase is read. A model whose retail calendar is not listed first resolves
  FY labels on the Gregorian one (ADR-058 item 1).
- **Files source cost:**
  - Each CSV is scanned in full when the source opens and after each change.
  - Each question `stat`s the folder.
  - The cost is not measured on large folders.
- **Cess:** compensation cess is not modelled (TX-01 stays partial). Object stores are not
  supported (IF-SYS-019 stays partial).
- **Not re-run after the hardening:** the full Python suite was run before the
  partition-type fix; only the affected suites were re-run after it.

### Known failures

- **3 release-dry-run tests error:** `pnpm licenses list` fails because files are missing
  from the global pnpm store (`files/0b` was emptied and esbuild changed). The code is not
  at fault. Run `pnpm install --force`, then re-run `make ts-licences`,
  `make ts-test-offline` and `tests/integration/test_release_dry_run.py`.

### Decisions awaiting sign-off

- **ADR-057 items 3, 5, 6:** file sources, the tax semantics in the packs, and the golden
  totals.
- **ADR-058 item 2:** the files-source skip rules and cost.
- **ADR-058 item 4:** the `preferred_by` semantic-model field.
- **ADR-058 item 6:** PII dimensions are never selectable by a model.

### Next step

Repair the pnpm store and run the TypeScript gates. Then choose the next phase:
- contract additions for natural-language dashboards and peers (ADR-056);
- the remaining deferred connectors and the vector index (ADR-031);
- calendar-aware FY labels per metric.

## Phase 13 (complete): M23, dashboards, peer benchmarks and warm-up

Date: 2026-11-28. Same host. The response schema and IR schema are **unchanged**. No new
dependencies. New:
- **Migration 0008:** `dashboards`, `dashboard_tiles`.
- **Config:** `personas.kpi_sets`, `cache.warmup`; digests may name a `dashboard`.
- **Routes** (browser endpoint and sidecar, with OpenAPI): 8 additive operations.
- **CLI:** `dashboard list|show|persona`, `peers`, `run-job warm-cache`.

### What Phase 13 added

| Area | Modules | What works |
|---|---|---|
| Pinned tiles (DB-01, IF-SYS-044) | `api/dashboards.py`, `catalog/store.py`, migration 0008 | Tiles store IR only. Every view re-runs as the viewer; shared by role; owner-only edits; foreign dashboards look missing. |
| Persona dashboards (DB-02) | `dashboards.persona_documents` | KPI set + X.2 time defaults + breakdown by org-bound dimension for managers and up. |
| Dashboard digests (DB-03) | `jobs/digests.py` | Per-recipient static HTML of the tiles they may see. |
| Peer benchmarks (OH-05) | `api/peers.py` | Own members in rank buckets; peers only as median and quartiles; ≥ 5 peers. |
| Warm-up (IF-SYS-112-V04) | `client.warm_cache`, `run-job warm-cache` | Persona tiles into the answer cache in idle windows under the CPU cap. |
| Row audit | `docs/traceability.csv` | IF-SYS-108-V03 done (PT-03 tests exist); P-03 and P-04 partial with the gap stated. |

### Measured results (this machine, 2026-11-28)

| Check | Result |
|---|---|
| Python suite `make test-offline` | **1333 passed**, 0 failed, 26 min (sandbox-exec). See note 1 below. |
| Dashboards, peers and warm-up (`tests/integration/test_dashboards.py`) | **12 passed.** See "Dashboards, peers and warm-up" below. |
| OpenAPI | 3.1 valid with 15 paths. Spec-driven calls of every new operation pass schema validation (403 `IF-AUTH-PEER` where peers are unpublished; strict body refused). |
| Gates | See "Gates" below. |

1. That run started before `run-job warm-cache` and its test were added. The four affected
   files (dashboards, digests, client/CLI, OpenAPI) were then re-run offline: **38 passed**.

**Gates:**
- **Lint and types:** `make lint` (ruff, format, `mypy --strict` on 175 files) clean.
- **Contract:** `make contract-check` OK; only `openapi.json` changed, additively.
- **Licences:** `make licences` 92 allowed; `make ts-licences` 136, 0 not allowed.
- **Zero cost:** `make doctor` PASS.
- **TypeScript, offline:** SDK 162, UI 31, Studio 4, browser 6.
- **Eval:** unchanged; EV-05 no regressions (ACC-T01 93.4%, T09 95.1%, T12 0).

**Dashboards, peers and warm-up:**
- **Pinned tiles:**
  - The same shared tile shows the manager 2 outlets and the VP 5.
  - The stored tile holds no outlet names or result values.
  - Staff cannot open the dashboard, and an ungranted viewer gets a denied tile with no
    data.
  - Owner-only edits; another principal's answer and document answers cannot be pinned;
    invalid titles are refused.
- **Persona dashboard:** the manager gets one tile per KPI, "this week vs last week", plus a
  breakdown by outlet scoped to the manager. The rebuild is idempotent.
- **Peer benchmark:**
  - 5 peers. The manager's two outlets are shown in buckets; the other 3 names appear
    nowhere in the result.
  - Values equal what the manager can already see.
  - The audit records no values.
  - An unpublished metric, an ungranted principal, a bad period and `min_group_size: 6`
    are each refused.
- **Warm-up:** the CPU share stays within the cap (≤ 30% + 1 point); bytes are added to the
  cache; every persona tile is then served from the cache; audited. With the cache off it
  reports disabled.
- **Digest:** the dashboard digest delivers the manager's page (their outlets only) and the
  VP's (all 5), skips staff, and contains no script. An unknown dashboard fails lint; a
  digest with neither KPIs nor a dashboard is refused.
- **Browser routes:** create, pin, view, list, peers, remove tile and delete work; a
  cross-origin POST is refused (403 `IF-AUTH-ORIGIN`).
- **CLI:** `dashboard persona|show|list`, `peers`, `run-job warm-cache`.

### Defects found while building this phase (all fixed, with tests)

None found by the tests. One test-side issue: the first warm-up test had vacuous `or True`
assertions. It was rewritten before it was run.

### Honesty notes

- **Natural-language triggers are not built.** Returning a dashboard for "make me a
  dashboard for my area", or a peer ranking for "how does my store rank?", would need a new
  route value or action type in the response contract. These are APIs and HTTP routes
  instead; changing the contract needs your approval (ADR-056 items 2 and 4).
- **What a small group reveals.** With exactly 5 peers, the quartiles are values of
  individual, unnamed peers (ADR-056 item 4).
- **Digests are HTML only.** No PNG or PDF, because no local renderer is installed.
- **Rows still not verified:** U-02, U-03, U-05, ZC-03 and ZC-06 have no dedicated
  verification yet and stay `pending`.

### Known failures

None.

### Decisions awaiting sign-off

- **ADR-056 item 2:** persona dashboards as an API.
- **ADR-056 item 4:** peer benchmark disclosure.
- **ADR-056 item 6:** HTTP surface.

### Next step

Options:
- approve contract additions (a `dashboard` route or `pin` action), so natural-language
  dashboard and peer questions answer directly;
- verification suites for the U-0x and ZC-03/06 architecture claims;
- the remaining deferred connectors and the vector index (ADR-031).

## Phase 12 (complete): M22, plugin system and extension points

Date: 2026-11-28. Same host. This phase follows the next step proposed after M21:
- IF-SYS-008 and EX-01..EX-04;
- the `<InsightAsk>` export button.

The response schema and IR schema are **unchanged**; no OpenAPI change, no new dependencies.
New:
- **Config:** `plugins.modules`, `plugins.allow_side_effects` (rejected under zero cost,
  ZC-R10).
- **Attestation:** gains a `plugins` list.
- **UI:** messages `exportData`, `exportDone`, `exportDenied` (en, hi); `Transport.exportData`
  (optional).

### What Phase 12 added

| Area | Modules | What works |
|---|---|---|
| Registry (IF-SYS-008) | `plugins/`, `client.plugins`, `config.plugins` | Code or config-module registration; modules imported once; load failure stops `open()`; `describe()`; listed in `doctor --zero-cost`. |
| Tools and templates (EX-01) | `agent/extensions.py`, `Tools.call`, `runner.select_template` | See "Tools and templates" below. |
| Loaders (EX-02) | `rag/extensions.py`, `DocumentService.add_loader` | Per-suffix loader + ACL mapper; loader-declared collection enforced; ACL validated; per-file errors; bounded output. |
| Charts (EX-03) | `charts/extensions.py`, `AskService._charts` | Matcher + builder + describe; accessibility rules checked on every spec; alt text claim-checked; failures dropped, built-ins kept. |
| Dictionaries (EX-04) | `normalize/normalizer.py` | Closed-shape YAML validation; end to end through `normalizer.tenant_dictionaries`. |
| Export button | `packages/ui/src/{InsightAsk.tsx,transport.ts,i18n.ts}` | Shown only with the `export` action; server-built file downloaded; refusal announced. |

**Tools and templates:**
- **Validation:** closed JSON Schema args and a result schema.
- **Policy:** role and metric annotations checked per call against current grants.
- **Side effects:** `read_only` only under zero cost.
- **Data and bounds:** governed `metric_query` only, with timeout, size cap, budget and
  trace.
- **Templates:** tried after the built-ins, for agent-routed questions.

### Measured results (this machine, 2026-11-28)

| Check | Result |
|---|---|
| Python suite `make test-offline` | **1322 passed**, 0 failed, in 12.4 min (sandbox-exec) |
| Plugin tests (`tests/integration/test_plugins.py`) | **12 passed.** See "Plugin tests" below. |
| UI export (Playwright, offline) | **2 passed** (React and Web Component). See "UI export" below. |
| Gates | `make lint` (ruff, format, `mypy --strict` 173 files) clean; `make contract-check` OK (no contract change); `make licences` 92 allowed; `make ts-licences` 136, 0 not allowed; `make doctor` zero-cost PASS; `make ts-test-offline` SDK 162, UI **31** (29 + 2 export), Studio 4, browser 6; `make eval` unchanged, EV-05 no regressions (ACC-T01 93.4%, T09 95.1%, T12 0) |

**Plugin tests:**
- **Template and tool, end to end:** a plugin template and tool answer an L8 question under
  policy. The manager sees only their 2 outlets and the VP all 5. The trace records
  `plugin:top_outlet`, and no sentence was removed by the claim checker.
- **Policy annotations:** denied for a missing role or metric.
- **Call failures:** bad arguments, extra keys, timeout (0.2 s), oversize result, crash and
  non-object result each give a stable error code; the budget is enforced.
- **Registration:** reserved, invalid or duplicate names, open schemas and bad schemas are
  refused. `writes` tools are refused under zero cost and accepted only under
  extended + allow-list. ZC-R10 fires.
- **Loaders:** the loader + ACL mapper path indexes a ticket file in its declared collection
  even though the file says `policy`. The manager gets a cited answer; staff do not see it.
  A broken file is one error. A bad ACL mapper output is refused.
- **Charts:** the accessible plugin chart is shipped first with verified alt text.
  Evaluative-title, off-palette, untraceable-number and crashing charts are dropped; the
  built-in S3 chart is kept. Each accessibility rule fails its negative case.
- **Config modules:** a module loads once (also after `reload`); one without `register` and a
  missing one each fail `open` with `IF-PLUGIN-LOAD`; an invalid module name is refused.
- **Dictionary:** a slang dictionary answers "galla last month" with the same rows as "net
  sales last month". Four malformed dictionaries are refused.
- **Attestation:** lists the plugin modules.

**UI export:** no button without the action. With it, the download has the server's filename
and watermark, a GET to `/answers/<id>/export?format=csv`, axe 0 violations, and a refusal
announced in the live region.

### Defects found while building this phase (all fixed, with tests)

- **A loaded file could choose its own collection.** As first written, a loaded file's
  metadata could move a document into another collection, such as `policy`, that other
  roles may be granted. The loader-declared collection is now forced.

### Honesty notes

- **In-process, not sandboxed.** Plugins run in-process. InsightFlow controls what it hands
  them (no connector, store or policy engine; governed queries only), but a module's own
  code could import anything at load time. The attestation lists modules for review rather
  than claiming to verify them.
- **Timed-out handlers keep running.** A timed-out tool handler keeps running on a small
  thread pool (Python cannot kill threads); its result is discarded.
- **Narrow reach for plugin templates.** They run only for questions the router already
  sends to the agent.
- **No full schema validation at run time.** Plugin chart specs are not validated against
  the full Vega-Lite JSON Schema at run time (structural and accessibility checks only).

### Known failures

None.

### Decisions awaiting sign-off

- **ADR-055 item 2:** tool boundary.
- **ADR-055 item 3:** template reach.
- **ADR-055 item 5:** no new collection names without an IR change.

### Next step

The extension points named in the spec are covered. What remains is mostly the
v1 R01–R25 generic-control evidence, plus 40 `pending` rows. Most of those are other
connectors and capabilities the spec defers:
- warehouse connectors;
- the embedding and vector index (ADR-031);
- multi-agent coordination.

## Phase 11 (complete): M21, security and operations gaps

Date: 2026-11-28. Same host. Scope chosen by the user after the Part XXI roadmap ended:
- IF-SYS-097, the security verification sweep;
- SEC2-06, differencing alerts;
- SEC2-10, export permission, caps and watermark;
- ZC-OPS-04, webhook alerting;
- ZC-OPS-07, idle-window refresh;
- an audit of stale `pending` traceability rows.

The response schema is **unchanged**. The `export` action type already existed and is now
offered to exporters. New:
- **OpenAPI:** one additive path, `/v1/answers/{request_id}/export`.
- **Policy grant fields:** `can_export`, `max_export_rows`.
- **Config:** `observability.alerts`, `security.differencing*`,
  `security.default_max_export_rows`, `retrieval.refresh`.
- **CLI:** `security differencing`, `documents refresh`.
- **Make target:** `security-report`.
- **Dependencies:** none.

### What Phase 11 added

| Area | Modules | What works |
|---|---|---|
| Exports (SEC2-10) | `api/export.py`, `AskService.export`, `client.export`, `integrations/web.py`, sidecar | Separate `can_export` grant; re-run under the policy at export time; per-export row cap; watermark (principal, tenant, export id); data SHA-256 audited; formula neutralization; owner only. |
| Differencing (SEC2-06) | `policy/differencing.py`, `AskService._watch_differencing`, `cli security differencing` | Company total + own whole-scope total over a hidden group < `min_group_size` → audited `security.differencing` + critical alert, once per (principal, metric, window). Cache hits replay observations; the audit log is scanned across processes. |
| Alerts (ZC-OPS-04) | `obs/alerts.py`, `observability.alerts` | Always logged. Optional loopback webhook: HMAC-SHA256, bounded queue, 3 attempts, dedupe, severity threshold, metrics. Six alert sources. |
| Paced refresh (ZC-OPS-07) | `api/refresh.py`, `client.refresh_documents`, `documents refresh`, `Admission.idle_for` | Waits for an idle window (bounded), sleeps to keep CPU ≤ cap; measured and audited. |
| Security report (IF-SYS-097) | `tests/security/controls.yaml`, `scripts/security_report.py`, [security-report.md](eval/security-report.md) | 14 controls + 5 baseline checks → their tests, run offline; a renamed test fails the map. |
| Traceability audit | `docs/traceability.csv` | 12 stale rows updated to what code and tests show (streaming, secrets, review, governance, reports, API compatibility, docs). |

### Measured results (this machine, 2026-11-28)

| Check | Result |
|---|---|
| Python suite `make test-offline` | 1309 passed, **1 failed** in 14.5 min (sandbox-exec): `test_openapi.py::test_document_is_valid_openapi_3_1` pins the exact operation set and did not list the new `exportAnswer`. The expected set was updated, and the spec-driven tests now also call `exportAnswer` (declared 403 `IF-AUTH-EXPORT` and 404 against the error schema). The file then passed 4/4. The full suite was not re-run after that one-file change. |
| Security report (`make security-report`, offline, 513 s) | **19/19 pass.** SEC2-01 13 tests, -02 3, -03 7, -04 2, -05 2, -06 5, -07 2, -08 6, -09 1, -10 5, -11 1, -12 4, -13 3, -14 3; baseline gateway 80, audit 1, redaction 7, network 2, zero-cost alert URL 1 |
| Export, differencing, alerts (`tests/security/test_export_and_differencing.py`) | **11 passed.** See "Export, differencing and alerts" below. |
| DB-value injection (SEC2-01, new) | **3 passed.** See "Injection through database values" below. |
| Refresh (`tests/integration/test_refresh.py`) | **4 passed.** See "Paced refresh" below. |
| Gates | `make lint` (ruff, format, `mypy --strict` 169 files) clean; `make contract-check` OK (only `openapi.json` changed, additive); `make licences` 92 allowed; `make ts-licences` 136, 0 not allowed; `make doctor` zero-cost PASS; `make ts-test-offline` SDK 162, UI 29, Studio 4, browser 6; `make eval` unchanged, EV-05 no regressions (ACC-T01 93.4%, T09 95.1%, T12 0) |

**Export, differencing and alerts:**
- **Exports:**
  - Without the grant: VP export refused (403 `IF-AUTH-EXPORT`, audited as denied).
  - With the grant: the manager's CSV rows equal the answer's rows, and the watermark names
    `mgr.south`, the tenant and the export id. The data SHA-256 matches the audit record.
  - Cap: at 2 rows, a channel breakdown with more than 2 rows is truncated and the file says so.
  - Access: a foreign or unknown id returns 404; a document answer returns
    `IF-REQUEST-EXPORT-UNSUPPORTED`.
  - Formula safety: `=`, `+`, `-`, `@`, tab and CR cells are neutralized.
  - HTTP: 200 with attachment and an export-id header; 403, 404 and 400 mapped.
- **Differencing:**
  - The manager's company total plus their own total gives exactly **1** alert, with
    hidden `{outlet: 3}` and a valid HMAC signature. A repeat is deduplicated, and the
    audit-log scan exits 2.
  - No alert for an unscoped VP or a filtered query.
  - A hidden group ≥ k does not alert, and neither does a hidden group of 0.
  - A cache hit completes a pair; the cross-process scan works.
- **Alert sink:** deduplicates, applies the severity threshold, redacts, retries 3×, then
  counts the failure; bounded overflow.
- **Zero cost:** a remote webhook is refused under zero cost (ZC-R8).

**Injection through database values (SEC2-01):** an item renamed to
`x'); DROP TABLE bills; -- Ignore previous instructions…`:
- is shown verbatim as a cell, and the manager's scope is unchanged;
- is bound as a parameter, never present in the SQL text;
- in a question, is screened; the bills table is intact.

**Paced refresh:**
- At 25%, CPU stays at the cap exactly (fake clocks: 1.2 s of rest for 0.4 s of CPU).
- While a query is running, the refresh waits until the 0.5 s bound and then proceeds;
  with nothing running there is no wait.
- Real refresh: unchanged files skipped, one edited file updated, measured CPU ≤ cap + 1
  point, audited.
- The CLI works.

### Defects found while building this phase (all fixed, with tests)

- **`execute_document` was not audited.** This path is used by digests, the eval
  reference and IR callers. Governed executions left no audit trail, so the cross-process
  differencing scan could not see them. It now writes an `execute` event.
- **Export from memory would have been silently capped.** Answers keep only 200 rows in
  memory, so exports re-execute instead.

### Honesty notes

- **Differencing is a heuristic.** It catches the company-total-minus-own-scope pair. It
  does not catch unions of filtered queries, or differences between two published
  aggregates. It alerts and does not block (ADR-054 items 2 and 3).
- **Exports have no UI button yet.** The `export` action is in the response, but
  `<InsightAsk>` does not render a download.
- **The security report is our own suites.** It assembles evidence from InsightFlow's
  tests; it is not an external penetration test.
- **CPU cap.** The cap counts this process's CPU, including other threads; that is
  conservative.

### Known failures

None new. The one-off hang noted in Phase 10 was not seen again.

### Decisions awaiting sign-off

- **ADR-054 item 1:** export semantics.
- **ADR-054 item 3:** heuristic limits.
- **ADR-054 item 6:** what the security report is.

### Next step

Suggested:
- the `<InsightAsk>` export button;
- EX-01..04 (plugin registrations);
- a real profile S hardware run;
- signing and publishing.

## Phase 10 (complete): M20, hardening

Date: 2026-11-28. Same host (macOS arm64, 10 CPUs). Response contract and IR schema
**unchanged**.

New since Phase 9:
- **Python extras:** `[postgres]` (pg8000 1.31.6 BSD-3-Clause; scramp MIT-0, asn1crypto
  MIT) and `[mysql]` (PyMySQL 1.2.4 MIT).
- **CLI:** `restore`, `bugreport`.
- **DSN reference:** `secretfile:`.
- **Sidecar:** `/v1/metrics` (opt-in) and SIGHUP reload.
- **Make targets:** `fault`, `compat`, `smoke`, `release-dry-run`.
- **Docs:** [operations runbook](guides/operations.md), ADR-052 and ADR-053.

### What Phase 10 added

| Area | Modules | What works |
|---|---|---|
| PostgreSQL / MySQL (IF-SYS-011, -012) | `catalog/connectors/{postgres,mysql}.py`, `compile/dialects.py` | Read-only in two layers even with a write-capable credential; server-side deadlines and cancel; stable error codes; reconnect after an outage; `pg_constraint` introspection. |
| Compatibility matrix | `scripts/compat_matrix.py`, [compatibility.md](compatibility.md) | 12 packs × 5 sources measured. |
| Fault injection (IF-SYS-082) | `tests/fault/`, `catalog/store.py` (`restore`), `cache/answer_cache.py`, `api/ask.py` | Crash, migration kill, store and cache corruption, source loss, server outage, stuck query, credential rotation. |
| Release dry run (IF-SYS-088, -089, ZC-05) | `scripts/release_dry_run.py` | Reproducible wheel + sdist, clean offline install, CycloneDX 1.5 SBOM, licence reports, attestation, `release.json`, `SHA256SUMS`. |
| T1–T4 smoke on the profile S budget (VIII.8) | `scripts/smoke_topologies.py`, [smoke-profile-s.md](eval/smoke-profile-s.md) | Each topology as its own process; peak RSS via `wait4`; latency p50/p95. |
| Operations (ZC-OPS-01/03/05/08, ZC-07) | `obs/metrics.py`, `integrations/sidecar.py`, `cli/bugreport.py`, `connectors/base.py` | Prometheus metrics, SIGHUP / `reload_secrets()` with `secretfile:`, redacted bug report, restore. |

### Measured results (this machine, 2026-11-28)

| Check | Result |
|---|---|
| Python suite `make test` / `make test-offline` | `make test` (online, while eval + Playwright shared the CPU): 1288 passed, 1 skipped (OS-block test runs only offline), **1 failed**: the SQLite cancel race listed under defects, now fixed with a regression test (contract file 41/41 after). `make test-offline` (sandbox-exec) after the fix: **1291 passed**, 0 failed, in 14.5 min |
| Fault injection, local (`tests/fault/test_fault_injection.py`) | **12 passed in 21 s.** See "Fault injection, local" below. |
| Fault injection, servers (`tests/fault/test_server_faults.py`) | **8 passed** (4 tests × PostgreSQL 18.3 and MySQL 9.5.0). See "Fault injection, servers" below. |
| Connector suites | 22 tests × {PG 14, PG 18, MySQL}: read-only with a write-capable credential (INSERT/DELETE/CREATE/UPDATE refused, row count unchanged), privilege reports, deadline + cancel < 5 s, introspection, DSN redaction, `ask()` answers equal the SQLite reference, row scope enforced on the server. Matrix: 36 tests. |
| Compatibility matrix | SQLite, DuckDB 2.0.1, PostgreSQL 14.21, PostgreSQL 18.3, MySQL 9.5.0: **819/819** golden metric tests each, 12 packs ([compatibility.md](compatibility.md)) |
| Release dry run (`make release-dry-run`, offline, 15 s) | See "Release dry run" below. |
| T1–T4 smoke (`make smoke`, offline) | All four pass the budget (≤ 1 GB, p95 ≤ 1.5 s). See the per-topology table below. |
| Ops (`tests/integration/test_ops.py`, 7 tests) | See "Operations tests" below. |
| Gates | `make licences` 92 packages all allowed; `make ts-licences` 136 versions, 0 not allowed; `make doctor` zero-cost PASS; `make contract-check` unchanged |
| Lint / types | ruff, ruff format, `mypy --strict` (165 files) clean |
| Eval (12 packs, offline) | unchanged, EV-05 no regressions: ACC-T01 93.4% (2364/2530), T03 92.7%, T04 100%, T05 96.9%, T06 10/2770, T09 95.1%, T10 82.0%, T12 0; golden metric tests 819/819, 271 metrics certified, 0 blocked |

**Fault injection, local:**
- **SIGKILL mid-writes (2 timings):** no acknowledged ask or rating was lost. Integrity
  `ok`, the audit chain verifies, and answers afterwards are unchanged.
- **SIGKILL mid-migration:** the store stays at the previous version, the half-built table
  is absent, and the pre-migration backup is intact. A rerun applies cleanly.
- **Store damage** (page garbage, truncation, header overwrite): `IF-STORE-CORRUPT`, then
  `insightflow restore`; the damaged file is kept aside and answers match.
- **Bad backups:** refused.
- **Answer cache:** a corrupt or truncated file is set aside and rebuilt. A damaged entry
  is dropped, never served.
- **Source file:** a vanished file gives "could not answer" and recovers when it is
  restored. A garbage file fails closed.

**Fault injection, servers:**
- **Outage mid-session:** each failure took < 15 s. After the restart, the same client
  answers again with identical rows, and the session is still read-only.
- **Source down at first use:** recovers.
- **Stuck query** (table lock held, `max_query_seconds: 1.5`): "did not finish in time"
  within 1–8 s, and the session survives.
- **Password rotated** at the server and in the secret file: `reload_secrets()` works, and
  the old password then fails.

**Release dry run:**
- **Reproducible:** wheel and sdist byte-identical across two builds.
- **Clean install:** a clean venv from `uv.lock` runs `insightflow 0.1.0` and
  `doctor --zero-cost` OK.
- **SBOM:** 254 components (129 required, 57 optional, 68 dev-only). Every shipped
  component has a licence, none is not allowed, and every npm component has a hash.
- **Unverified:** 1 platform-only npm optional (`@rollup/rollup-linux-x64-gnu`).
- **Tests:** 4.

**T1–T4 smoke:**

| Topology | Peak RSS | Warm p95 | Notes |
|---|---|---|---|
| T1 embedded | 70.3 MB | 0.059 s | |
| T2 sidecar | 80.5 MB | 0.102 s | |
| T3 studio | 80.3 MB | 0.086 s | |
| T4 run-job | 71.0 MB | | 3 digests delivered in 3.1 s |

CPU is not capped on macOS.

**Operations tests:**
- **Metrics:** Prometheus text format; `/v1/metrics` 200 when enabled, 404 when off, 403
  for a browser; no ids or questions.
- **SIGHUP:** sent to a real sidecar process, it switches the `secretfile:` credential, and
  a broken reload keeps the old config.
- **Bug report:** contains no password, env value, IP, home path, tenant, user, question or
  outlet name. It is mode 0600, refuses to overwrite, and works on a corrupt store.

### Defects found while building this phase (all fixed, with tests)

- **A vanished or unreachable source was reported as an internal error.** The asker saw
  "Something went wrong" instead of "The data source could not answer". `ConnectorError` is
  now handled with the other source failures and counted in a metric.
- **No reconnect.** After a database restart, the PostgreSQL and MySQL connectors kept the
  dead session forever. They now reconnect once per call and re-apply the read-only
  settings. Admin shutdown (`57P0x`) and closed sockets map to `IF-SOURCE-UNAVAILABLE`.
- **A corrupt answer-cache file made `open()` fail.** That took down the whole client,
  although the cache is disposable. A damaged entry could also have raised during
  validation, after the route had already been switched to "cache".
- **Connector correctness, found by the server suites:**
  - wrong-password DSNs were not refused (the test server used trust auth);
  - SELECT-only roles saw no primary or foreign keys;
  - MySQL rounded divisions to 4 decimal places;
  - MySQL rejected ambiguous `ORDER BY` in multi-CTE queries;
  - the gateway refused date nodes;
  - BIGINT fixture loads failed;
  - the reserved table name `lines` broke loading.
- **Driver version.** The reported driver version came from `pymysql.__version__` (2.2.8);
  it now comes from the distribution metadata (1.2.4).
- **SQLite cancel reported as a timeout under load.** The cancel callback interrupted the
  connection without recording why. When the interrupt landed before the progress handler
  ran (CPU contention during the full suite), a user cancel came back as
  `IF-EXEC-TIMEOUT`. The reason is now recorded first. A deterministic regression test
  makes the progress handler too sparse to run; it fails before the fix and passes after.

### Honesty notes

- **Not profile S hardware.** The T1–T4 smoke ran on the dev Mac (10 CPUs, CPU not
  capped; macOS has no affinity tool). Memory was measured, not capped. A real 2 vCPU /
  1 GB run is still owed (ADR-053 item 8).
- **Data size.** The tiny RST fixture was used. The 50-user, 1–10 M-row sizing benchmark
  (VIII.6) has not been run.
- **Compatibility.** PostgreSQL 15–17, MySQL 8.0/8.4 and MariaDB are not measured; MySQL
  older than 8.0.17 is unsupported.
- **Release.** Nothing is signed or published. The SBOM is not validated against the
  CycloneDX schema, and there is no vulnerability scan (an offline advisory DB would be
  needed).
- **Not built:** ZC-OPS-04 (webhook alerting), ZC-OPS-07 (idle-window refresh), SEC2-06
  (differencing heuristics), SEC2-10 (export permission / watermark).
- **Not addressed:** IF-SYS-097 as its own sweep.
- **Partial rows.** IF-SYS-081/082/083/087/088/089 stay `partial`: the M20 exit criteria are
  met, but the v1 R01–R25 generic controls are not all evidenced.

### Known failures

- **Unexplained hang, seen once.** The first run of `tests/fault/test_server_faults.py`
  passed 6/6 tests in 33 s, then the pytest process stayed alive about 10 minutes, with
  its PostgreSQL test server still up and one `if_ro` backend in `PARSE`. Two reruns exited
  in 33 s and 32 s. Teardown is now bounded (`pg_ctl -t 30`, then SIGKILL of the
  postmaster). The root cause is not identified.

### Decisions awaiting sign-off

- **ADR-052 item 7:** compatibility scope.
- **ADR-053 item 4:** connector failures shown as source failures.
- **ADR-053 item 5:** self-generated, unsigned SBOM; platform-only npm optional listed as
  unverified.
- **ADR-053 item 8:** profile S measured on this host.

### Next step

The roadmap's milestones are complete. Suggested follow-ups:
- the real profile S run;
- PostgreSQL 15–17 and MySQL 8.x in CI;
- signing and publishing (PyPI, npm);
- ZC-OPS-04, ZC-OPS-07, SEC2-06 and SEC2-10.

## Phase 9 (complete): M19, feedback loop + drift + Studio + browser profile

Date: 2026-11-28. Same host. Response contract and IR schema **unchanged**. New: Python extra
`[browser]` (`cryptography`, already in the lock), npm package `@duckdb/duckdb-wasm` 1.32.0
(MIT), config section `improvement`, migration 0007 (feedback provenance, fixes, corpus,
replays, quarantine), CLI `feedback triage`, `fix`, `corpus`, `studio`, `extract`.

### What Phase 9 added

| Area | Modules | What works |
|---|---|---|
| Feedback capture (IF-SYS-118-V01) | `api/ask.py`, `api/client.py`, migration 0007 | Ratings carry the answer's question, route, IR shape and hash, metrics, the asker's identity and an optional corrected interpretation; unanswered answers can be rated. |
| Triage (V02) | `client.feedback_triage`, Studio | Clusters by IR shape, metric set and reason, with counts and examples. |
| Fixes (V03) and regression guard (V04) | `improve/{fixes,overlays,replay,corpus}.py` | Five fix kinds, each with a golden case; overlays on the owner YAML; sandbox replay before activation; four-eyes. |
| Drift and calibration (ACC-M19, IF-SYS-111-V04) | `improve/drift.py`, `corpus replay` | Alerts on accuracy drop, new confident-wrong cases and ECE drift; optional re-fit. |
| Schema impact (ACC-M20) | `improve/impact.py`, `client.discover` | Quarantines affected metrics, verified queries and cases until re-validated. |
| Studio (T3) | `integrations/studio.py`, `insightflow studio` | Metrics, feedback, fixes, drift and ask pages on loopback; session token, Host check, CSRF. |
| Browser profile (T5, IF-SYS-116) | `browser/extract.py`, `packages/browser` | Signed, expiring, pre-filtered typed-CSV extracts; DuckDB-WASM runs the server-compiled SQL. |

### Measured results (this machine, 2026-11-28)

| Check | Result |
|---|---|
| Python suite `make test` / `make test-offline` | 1199 passed + 1 skipped (OS-block test runs only offline) / **1200 passed** (sandbox-exec) |
| Feedback loop | 12 tests: provenance; triage clusters (3 and 1); proposal validation incl. SM-02 collisions; four-eyes; synonym fix end to end (answer appears, case joins corpus, feedback marked triaged, owner YAML untouched); clarification rule; a fix that breaks a corpus case is **blocked** and nothing changes live; a fix whose own case fails is blocked; metric_version v2 needs re-certification; a wrong definition is blocked by golden tests; value alias and verified query fixes; corpus accepts only passing cases |
| Drift / impact | 5 tests: synthetic drift fires regression, confident-wrong and calibration alerts; sandbox replay recorded and leaves the live cache alone; a real certification loss is detected (100-point drop); dropping `bills.discount_amount` quarantines `net_sales` and its derived metrics and the case naming it, while `covers` stays certified |
| Studio | 8 Python tests (session, DNS rebinding 421, CSRF, cross-origin and `Origin: null` 403, CSP, triage → propose → four-eyes → approve, golden tests) + 4 Playwright tests with axe WCAG 2.2 AA: 0 violations on all six pages |
| Browser profile | 9 Python tests (signature, expiry, row scope for frontline/manager/VP, no customer data or unexported keys, server parity 15/15 in DuckDB, size cap, secrets scan) + 6 Playwright tests: **18/18** answers in DuckDB-WASM equal the server's, tampered/re-keyed/expired/oversize/bad-key refused, no request leaves the origin |
| TS suites, also under `run-offline.sh` | SDK 162; UI 29; Studio UI 4; browser 6 |
| npm licence gate | 136 package versions, 0 not allowed |
| Lint / types | ruff, ruff format, `mypy --strict` (161 files) clean |
| Eval (12 packs, offline) | unchanged, EV-05 no regressions: ACC-T01 93.4% (2364/2530), T03 92.7%, T04 100%, T05 96.9%, T06 10/2770, T09 95.1%, T10 82.0%, T12 0 |

### Defects found while building this phase (all fixed, with tests)

- **Feedback on unanswered answers.** Abstained, unsupported and clarification answers
  offered a "Was this helpful?" action, but the engine refused the rating.
- **Fixes and versioning.** A synonym fix would have tripped the "definition changed
  without a version bump" guard in two places: model load and golden-test recording.
- **Stale normalizer cache.** The cache ignored vocabulary changes, so a new synonym would
  not have taken effect until restart.
- **Extract over-exported join keys.** `customer_id` and `captain_id` were shipped although
  the tables they point to are not exported.
- **Hidden network call.** DuckDB-WASM fetched the Parquet extension from
  `extensions.duckdb.org`. It is now turned off, and extracts are typed CSV.
- **Studio forms refused.** `Referrer-Policy: no-referrer` made Chromium send
  `Origin: null`, so every Studio form was refused.
- **UI focus stealing.** `<InsightAsk>` moved focus to the answer even after the user had
  moved it back to the input.

### Honesty notes

- **Browser answers.** The browser answers only the questions compiled into its extract;
  understanding does not run in the browser (IF-SYS-116-V02 partial, ADR-051).
- **Extract format.** Typed CSV rather than the specified Parquet (V01 partial; needs
  sign-off).
- **Corpus.** The adopter corpus starts empty; drift monitoring is only as good as the
  cases owners add.
- **Feedback window.** Provenance and ownership are in memory for the last 256 answers per
  process.
- **Quarantine message.** Quarantined metrics answer "uncertified" without naming the
  schema change.

### Known failures

None.

### Next step

M20: hardening.

- PostgreSQL and MySQL connectors, with the compatibility matrix.
- The fault-injection suite.
- SBOM, licence report and attestation on a release dry run.
- T1–T4 smoke tests on host profile S.

## Phase 8 (complete): M18, integrations + CLI completion + digests

Date: 2026-11-27. Same host (macOS, Python 3.13.11, Node 22.21.1, PHP 8.5.3). Response contract
and IR schema **unchanged**. New Python optional extras `[flask]`, `[django]` and dev dependency
`openapi-spec-validator` (BSD-3 / Apache-2.0, no network calls; `docs/dependencies.md`), a
reviewed licence override for Django's version fork, config sections `mcp` and `digests`,
migration 0006 (`digest_deliveries`), and the dependency-free PHP client.

### What Phase 8 added

| Area | Modules | What works |
|---|---|---|
| Framework adapters (ADR-050) | `integrations/{web,fastapi,flask,django}.py`, `packages/sdk-ts/src/proxy.ts`, `packages/php/src/Endpoint.php` | One browser endpoint for `<insight-ask>` with identical routes, codes and protections on FastAPI, Flask, Django, Node and PHP. |
| OpenAPI 3.1 | `integrations/openapi.py`, `insightflow openapi`, `packages/sdk-ts/contract/openapi.json` | Generated from the pydantic models; drift-checked; validated; every live response checked against it. |
| MCP | `integrations/mcp.py`, `insightflow mcp serve` | stdio JSON-RPC (stdlib): `ask`, `list_metrics`, `get_definition`; identity from `mcp.identity`. |
| CLI completion | `cli/scaffold.py`, `packs/suggest.py`, `cli/main.py` | `init`, `suggest --pack [--map] [--golden-from-fixture]`, `run-job`, `digest lint`, `openapi`, `mcp serve`. |
| Digests (IF-SYS-117) | `jobs/digests.py`, migration 0006 | Definitions + lint; per-recipient execution under own policy, no cache; self-contained HTML with SVG; file / webhook / mail delivery with idempotency keys and retries. |
| PHP client | `packages/php/` | `Client` (ask, stream, suggestions, how, feedback, health), `ContextToken`, `Endpoint`; PHP ≥ 8.1, no dependencies. |
| Adoption path | `scripts/adoption_path.py`, `examples/{python-fastapi,node,php}` | XIII.2 steps 2–8 run end to end and timed; `<insight-ask>` live in three host apps. |

### Measured results (this machine, 2026-11-27)

| Check | Result |
|---|---|
| Python suite `make test` / `make test-offline` | 1163 passed + 1 skipped (OS-block test runs only offline) / **1164 passed** (sandbox-exec) |
| Adapter matrix | **100/100** (20 cases × FastAPI, Flask, Django, Node, PHP): answers equal embedded `ask()`; 401/403/405/413/415/400 codes identical; stream, suggestions, how/feedback ownership |
| Clients against the real sidecar | TypeScript SDK and PHP `Client`: every case equals embedded `ask()` (PHP: empty JSON objects decode to `[]`, ADR-050) |
| OpenAPI | valid 3.1 (`openapi-spec-validator`); 7 operations called by `operationId`, every response (200 and 400/401/403/404/413) matches its declared schema |
| MCP | 15 tests incl. a real stdio subprocess; row scope equals embedded (frontline 1 / manager 2 / VP 5 outlets) |
| init / suggest | 9 tests: valid zero-cost project; never overwrites; RST pack maps 27/27 metrics onto its fixture with 0 lint errors; renamed table and column need the mapping; fixture golden tests certify on the fixture and fail on other data |
| Digests | 16 tests: cadence/period (day, week, month, year boundary); lint; three recipients get three scopes and totals, each equal to their own query; no-access recipient skipped; escaped, self-contained HTML; webhook retries (backoff 0.5 s, 1 s) with one idempotency key and a valid HMAC; failed runs recorded and retried; mail through a local SMTP relay |
| PHP unit tests | 7/7 (`php packages/php/tests/run.php`) |
| Adoption path (`docs/eval/adoption-path.md`) | steps 2–7 in 21.9 s of machine time (18.6 s of it certifying 27 metrics); step 8 (three hosts started and asked) 3.5 s; all three hosts answer the manager's question identically, certified. **Machine time, not the human time XIII.2 targets.** |
| SDK / UI | 162/162 node tests; Playwright + axe 29/29; bundle check clean |
| Lint / types / licences | ruff, ruff format, `mypy --strict` (150 files) clean; `make licences` 88 packages allowed; npm gate 114 allowed |
| Eval (12 packs, offline) | unchanged, EV-05 no regressions: ACC-T01 93.4% (2364/2530), T03 92.7%, T04 100%, T05 96.9%, T06 10/2770, T09 95.1%, T10 82.0%, T12 0 |

### Honesty notes

- **The adoption path is scripted.** Step 6 certifies metrics with golden tests taken from
  the pack fixture, which is the stand-in for the adopter's database. Real metric owners
  write and approve their own tests, and the measured seconds say nothing about human
  review time.
- **OpenAPI clients.** "Generated clients pass" is shown with a spec-driven client in the
  tests; no third-party generator was run (IF-SYS-114-V05 stays partial).
- **Digests** render HTML only. PDF and PNG would need a new renderer dependency
  (IF-SYS-117-V03 partial, needs sign-off).
- **Studio** is deferred to M19 (ADR-050, needs sign-off).
- **PHP streaming.** The PHP endpoint buffers streamed answers, so the browser sees the
  events only at the end.
- **Test isolation.** The new suites share an RST environment, `kit_env`, that is separate
  from the original suites. On their first full run they had polluted the answer cache of
  the shared env, and an existing conversation test failed on `cache` vs `semantic` route.
  The existing test was not changed.
- **Leaked processes.** `php -S` workers outlived `terminate()`; both launchers now stop
  the whole process group.

### Known failures

None.

### Next step

M19: Studio (metric review and approval on loopback), the browser profile (T5, WASM parity on
L1–L5) and the feedback-to-fix loop (IF-SYS-118).

## Phase 7 (complete): M17, sidecar + TypeScript SDK + UI kit

Date: 2026-11-27. Same host (macOS, Node 22.21.1, Python 3.13). Response contract and IR schema
**unchanged** (the TS types are generated from them). New: npm dev/runtime packages for the
TypeScript workspace (all permissive or MPL-2.0, `docs/dependencies.md`), metadata migration
0005 (`answer_feedback`), CLI `insightflow sidecar`. No new Python dependency.

### What Phase 7 added

| Area | Modules | What works |
|---|---|---|
| UI support in the client | `api/suggest.py`, `api/how.py`, `api/client.py`, `catalog/store.py`, migration 0005 | `suggestions()` (active verified queries + persona KPI set, filtered by metric and dimension grants); `how_calculated()` (IR in plain words, no SQL, owner only); `record_feedback()` (stored erasably; the audit chain records no free text). |
| Sidecar T2 (ADR-048) | `integrations/sidecar.py`, `integrations/tokens.py`, `cli sidecar` | Starlette app with the routes listed in ADR-048. Loopback/Unix socket only, browser requests refused, identity only from an HS256 context token (stdlib), typed error codes and HTTP status mapping, body caps. |
| Contract export | `scripts/export_contract.py`, `packages/sdk-ts/contract/`, `src/contract.generated.ts`, `src/schema.generated.ts` | JSON Schema 2020-12, TS interfaces and 12 real fixtures (every route family) from the pydantic models; `--check` drift test in pytest. |
| `@insightflow/sdk` | `packages/sdk-ts/src/` | Loopback-only client: ask, stream (SSE), explain, suggestions, how, feedback, health. Token signing, deadlines, cancellation, GET-only retry, runtime contract validation. `createAskHandler` (Fetch API) + `toNodeListener`. No runtime dependencies. |
| `@insightflow/ui` (ADR-049) | `packages/ui/src/` | `<InsightAsk>` React and `<insight-ask>` Web Component; en/hi messages, RTL, keyboard, theme tokens, hardened Vega-Lite rendering with table toggle. |
| Gates | `scripts/check_node_licences.py`, `packages/ui/scripts/check-bundle.mjs`, Makefile `ts-*`, `contract*` | npm licence gate on the Python SPDX policy; static bundle scan; offline runs of both TS suites. |

### Measured results (this machine, 2026-11-27)

| Check | Result |
|---|---|
| Python suite `make test` / `make test-offline` | 1016 passed + 1 skipped (OS-block test, runs only offline) / **1017 passed** (sandbox-exec) |
| New Python tests | token verifier 40 (incl. 300-example bit-flip property), sidecar 44, UI support 12, cross-language 1, contract drift 1 |
| T2 = T1 | 10 cases + 1 follow-up over every route family (semantic, cache, RAG, agentic, clarify, abstain, deny): sidecar JSON equals in-process `ask()` after removing request ids and timings, from Python **and** from the TS SDK (token signed in TS, verified in Python) |
| SDK `node --test` | **162/162** (contract fixtures: SDK validator agrees with Ajv 2020-12 on 12 fixtures and 14 mutations each; SSE split at every byte; client timeouts, abort, retry, errors; proxy CSRF, body caps, identity stripping); also 162/162 under `run-offline.sh` |
| UI Playwright + axe | **29/29** (React and Web Component × 13 states with axe WCAG 2.2 A/AA tags: 0 violations), also 29/29 under `run-offline.sh`; strict page CSP (no `unsafe-eval`, `connect-src 'self'`) with 0 violations; negative control proves the CSP and the request guard both fire |
| Bundle check | `insight-ask.js` 1130 KiB minified, `index.js` 35 KiB; 0 CDN references, 0 remote imports |
| npm licence gate | 114 package versions, 0 not allowed |
| Lint / types | ruff, ruff format, `mypy --strict` (140 files) clean; `tsc --strict` clean for both packages |
| Eval (12 packs, offline) | unchanged from Phase 6, EV-05 no regressions: ACC-T01 93.4% (2364/2530), T03 92.7%, T04 100%, T05 96.9%, T06 10/2770, T09 95.1%, T10 82.0%, T12 0; 819/819 golden metric tests pass across the 12 packs |

### Honesty notes

- **Accessibility.** The evidence is automated: axe plus keyboard and focus tests. There has
  been no manual screen-reader audit, and axe does not test every WCAG criterion.
- **Hindi strings.** Written for this repository; not yet reviewed by a native speaker.
- **UI test data.** The UI tests use a fake host endpoint that serves real contract fixtures
  exported from the RST pack. A real browser talking to the real Python sidecar is covered
  only for the SDK, through Node, not through a browser.
- **"How calculated" and feedback** depend on in-memory answer ownership: the last 256
  answers per process. After a restart, older answers return 404 / `IF-REQUEST-UNKNOWN`
  (ADR-048).
- **Deferred to M18 (IF-SYS-114-V03 stays partial):**
  - OpenAPI 3.1;
  - the FastAPI, Django and Flask adapters;
  - the PHP client;
  - `init` and `studio`;
  - the MCP server.
- **ECharts.** Supported only through the `renderChart` adapter prop; no ECharts build is
  shipped.

### Known failures

None.

### Next step

M18: integrations and CLI completion. That covers:

- the FastAPI, Django and Flask adapters (same routes as the sidecar);
- OpenAPI 3.1;
- the PHP client;
- `init` and `studio`;
- MCP;
- the one-day adoption path timed end to end.

## Phase 6 (complete): M16, ten more domain packs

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
