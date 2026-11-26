# InsightFlow — engineering rules for Claude Code

## What we are building
InsightFlow: an open-source, embeddable, zero-cost "ask your business data" framework.
One `ask(question, user_context)` call routes to cache → verified query → semantic metric →
constrained text-to-SQL → document RAG → bounded agentic planner, all sharing one semantic
layer, one canonical IR, one policy engine, one evidence model and one chart compiler.

Source of truth: `docs/spec/InsightFlow_v2_Master_Specification.md` (~101k lines, 11 MB).

## How to read the spec (it is too large to read whole)
- NEVER read the spec in full. Use `grep -n` on headings and IDs, then read only the needed range.
- Read order: header + Part I (lines 1–140), then the v2 parts:
  Part VIII zero-cost, IX unified architecture, X personas/hierarchy, XI accuracy,
  XII charts, XIII integration kit, XIV locale, XV security, XVI domain packs,
  XVII golden corpus, XVIII requirements §99–§118, XIX patterns, XX traceability,
  XXI roadmap, XXII supersession register.
- Part II (v1 §1–§98) is a repeated template. Read a subsystem's `### Responsibilities`
  and `### Explicit non-responsibilities` only. Treat its R01–R25 blocks as a generic
  checklist (validation, tenancy, limits, errors, observability, tests, rollback),
  not as 25 separate features.
- Where v1 and v2 conflict, v2 wins (Part XXII lists the conflicts).
- Find requirements by ID: `grep -n "IF-SYS-104-V03" docs/spec/*.md`.

## Non-negotiables
1. Zero cost: no paid API, no hosted service, no new infrastructure. Only permissive or
   weak-copyleft licences (MIT, BSD, Apache-2.0, ISC, MPL-2.0, PSF). No GPL/AGPL/SSPL/BSL
   runtime dependencies. Check each licence before adding a dependency and record it in
   `docs/dependencies.md`.
2. The deterministic path must work with every model disabled (`models.default_provider: none`).
3. Models only ever produce IR JSON validated against a closed schema. They never write
   executable SQL, decide permissions or produce numbers.
4. Security is enforced outside the model: tenant, org-hierarchy row scope, column, metric
   and document ACLs are applied by the policy engine on every IR node and tool call.
5. Every number in a narrative must trace to an evidence cell (claim checker). If it
   can't be traced, remove it.
6. All tests must pass with outbound network blocked.

## Honesty rules (most important)
- Never mark a requirement done unless real code, real tests and passing results exist.
  An interface, stub, mock, TODO or `pass` is NOT done.
- Never weaken, skip or delete a failing test to make CI green. Fix the code, or record the
  failure in `docs/PROGRESS.md` under "Known failures" with the reason.
- Never invent benchmark or accuracy numbers. Report only what the harness actually measured.
- If a requirement is ambiguous, contradictory or infeasible at zero cost, write it in
  `docs/DECISIONS.md` (ADR format) with the option you chose and why, then continue.
- Do not pad code or docs to look complete. Smaller and working beats large and hollow.

## Stack (pin versions in lockfiles)
- Python 3.11+, `uv` for env/lock, `ruff` + `mypy --strict` on `src/`, `pytest`, `hypothesis`.
- Core libraries: sqlglot (SQL AST/dialects), DuckDB (cache, file sources, fixtures),
  SQLite WAL + FTS5 (catalog, audit, lexical search, value index), pydantic v2 (contracts),
  jsonschema, PyYAML.
- Optional extras: `[vector]` sqlite-vec or hnswlib, `[embed]` onnxruntime,
  `[llm]` llama-cpp-python / Ollama HTTP, `[docs]` pypdf, pdfplumber, python-docx, openpyxl,
  `[server]` Starlette/FastAPI + uvicorn, `[forecast]` statsmodels.
- TypeScript: pnpm workspace, `@insightflow/sdk` (sidecar client) and `@insightflow/ui`
  (`<InsightAsk>` React + Web Component, Vega-Lite via vega-embed, no CDN).
- Connectors, in this order: SQLite, DuckDB, PostgreSQL, MySQL. Others come later, through the connector SDK.

## Repository layout
src/insightflow/
  api/ (client, ask, ask_stream, explain, response contract v2)
  config/ (schema, zero-cost guard)        context/ (UserContext, personas)
  catalog/ (discovery, metadata store)      semantic/ (metrics, dimensions, glossary, join graph, calendars)
  normalize/ (en, hinglish, hi, numbers, dates)   understand/ (intent, level L0–L8, slots)
  router/ (signals, decision table R1–R13)  ir/ (v2 nodes, validation, hashing)
  vql/ (verified query library)             valueindex/
  policy/ (RBAC, org hierarchy, RLS, column/metric/doc ACL, small-cell suppression)
  compile/ (sqlglot compiler, safety gateway, fan-out check)   execute/ (coordinator, admission, limits)
  verify/ (reconciliation, sanity bounds, freshness)  evidence/  claims/ (claim checker)
  confidence/ (calibration)   charts/ (shape classifier, Vega-Lite builder, a11y)
  narrative/ (persona templates)   rag/ (ingest, extract, chunk, FTS5, vector, fusion, citations)
  agent/ (FSM, tools, templates, decompose, forecast, threshold extraction)
  models/ (none, llamacpp, ollama; closed-schema output)   cache/   audit/   obs/
  packs/ (12 domain packs: yaml + fixtures generator + golden cases)
  eval/ (harness, scoring, reports)   cli/ (init, connect, discover, suggest, lint, doctor, eval, studio, mcp)
  integrations/ (fastapi, django, flask, mcp)
packages/sdk-ts/  packages/ui/
tests/ (unit, integration, property, security, network_denied, golden)
docs/ (spec/, PROGRESS.md, DECISIONS.md, dependencies.md, traceability.csv, guides/)

## Working loop for every task
1. `grep` the spec for the IDs in scope and read only those sections.
2. Write or extend tests first: unit tests, plus golden cases from Part XVII where relevant.
3. Implement the smallest complete version that passes.
4. Run: `uv run ruff check . && uv run mypy src && uv run pytest -q` and the network-denied suite.
5. Update `docs/traceability.csv` (requirement_id, module, test_ids, status: done|partial|deferred).
6. Update `docs/PROGRESS.md`: what changed, measured results, known failures, next step.
7. Make a small commit whose message names the requirement IDs.

## Definition of done for a phase
- Exit criteria from Part XXI met with measured evidence pasted into PROGRESS.md.
- Lint, types and tests are green, including network-denied.
- Traceability rows updated, with no "done" row that lacks a test.
- Every new dependency is listed with its licence.
- STOP and summarize for review before starting the next phase.

## Ask the human before
- Adding any dependency that makes network calls or has a non-permissive licence.
- Changing the public response contract or the IR schema after Phase 2.
- Deleting or rewriting a test someone else wrote.