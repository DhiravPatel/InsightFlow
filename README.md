# InsightFlow

Embeddable, zero-cost "ask your business data" framework: one `ask(question, user_context)`
call routing to cache → verified query → semantic metric → constrained text-to-SQL → document
RAG → bounded agentic planner, sharing one semantic layer, IR, policy engine, evidence model
and chart compiler.

**Status: Phase 20 (M30: semantic confident-wrong — every high-confidence answer in the corpus checked).**
`client.ask(question, user_context)` answers English, Hinglish and Hindi questions over
certified metrics with no model: normalizer → Tier 0 parser → value index → verified queries →
router (R1–R13) → policy-scoped compile → execution → verification → evidence bundle → persona
and language styling → claim checker (every shipped number traced to a result cell) →
Vega-Lite charts → response contract v2, cached and audited.

Phase 4 adds:

- **Document answers** over SOPs, policies and target sheets (Markdown, text, PDF, DOCX).
  Retrieval is lexical: SQLite FTS5 BM25 on bodies and headings, fused with RRF. Document,
  role and org-unit ACLs are applied inside the SQL, before ranking. Quotes are extractive and
  at most 40 words, with citations that are verified before they ship. The engine abstains
  when it finds no evidence. Text that looks like an injection is flagged and only quoted.
- **Agentic templates** that run with every model off:
  - `why_change`: additive or mix/rate decomposition, waterfall chart.
  - `on_track`: forecast method ladder, 80% interval, target taken from the targets document.
  - `policy_breach`: threshold extracted from the cited clause, breaching members listed.
  - `anomaly_scan` and `exec_brief`.

  All templates run under a bounded budget. Every tool call is re-authorized and recorded in
  a trace.
- **Optional local models** (Ollama on loopback, or llama.cpp with a SHA-256-checked file).
  They draft IR only: closed schema, values grounded through the value index, at most two
  repair rounds. Table questions compile to uncertified, policy-scoped SQL. With
  `models.default_provider: none` (the default) nothing here needs a model.

Phase 20 works through every answer the corpus found wrong at high confidence. "Daily active
users trend monthly" is now monthly (the "daily" in the metric's name no longer sets the
grain); a word several metrics share, resolved by the asker's role, now lowers confidence with
a stated reason; and 5 spec cases that ask about "yesterday" but expect "as of now" are
corrected in reviewable errata files instead of being edited. Out of fold, no answer in the
corpus was wrong with a high band (0 of 11,230; 95% CI 0.00–0.03%). These are the cases the
study itself surfaced, so it is a development-set figure, not a held-out one.

Phase 19 makes the agent's confidence come from its own checks. A "why did X change?" answer
no longer reads a value hidden for privacy as zero, prefers a breakdown whose parts add up to
the change, and says so in the answer, with a lower score, when none does. A policy-breach
answer no longer names rows with no person recorded as a person. Out of fold, no agentic
answer was wrong with a high band (0 of 1,910), and confident-wrong overall fell to 0.18%
(20 of 11,230; 95% CI 0.11–0.27%).

Phase 18 measures what "high confidence" is worth. On 11,230 golden-corpus answers, pooled
over four fixture variants and evaluated out of fold, 0.25% were wrong with a high band (95% CI
0.17–0.36%; release target ≤ 0.5%). A calibration fitted on that corpus ships with the release
(`confidence.builtin_calibration: true`, off by default). Adopters can fit their own from
private cases (`eval private --fit-calibration`) and install it through the governed path.

Phase 17 makes **follow-up questions** work like a conversation: "and last month?", "only the
top 3", "compare it with last year", "show it monthly", "why?", "same for Koramangala", in
English and Hinglish ("aur orders?", "kyun?", "pichle mahine se compare karo"). Each follow-up
gives exactly the answer the full question would. The state is kept in the local metadata store
(`privacy.persist_conversations`), so it survives restarts and is shared by sidecar workers, and
it is never visible to another user, policy or model version.

Phase 16 adds **median and percentile metrics** (`type: median`, `type: percentile` with
`percentile: 0.9`): first-response time, p90 delivery time and similar KPIs, computed the same
way (continuous interpolation) on SQLite, DuckDB, CSV/Parquet folders, PostgreSQL and MySQL,
and checked against an independent reference on all of them.

Phase 15 raises measured accuracy on the 12-pack golden corpus (no model enabled):

- **Document questions** ("What does the Sales playbook say about …?") go to the documents,
  and answers cite only the named document and the section that answers: citation precision
  98.8%.
- **What the data does not record** (how people feel, what they did not do) is abstained
  rather than denied or clarified: 100% on 96 unanswerable cases, English and Hinglish.
- **Fewer needless questions back:** no clarification from punctuation, plural dimension
  words or scope-escape wording (100% clarification precision).
- **Clarify-or-guess** (opt-in, `clarification_policy`): an ambiguous term is answered only
  when every reading agrees within the owner's tolerance, with the alternatives named.
- **Semantic layer first:** a certified metric's label or synonym is never answered by table
  SQL, now tested across packs.
- **Hinglish parity:** every corpus case is asked in English and Hinglish; the accuracy gap
  is 0.2 points.

Phase 14 verifies the architecture and completes the India context:

- **Architecture claims as tests.** Each of these is a test that fails if the claim breaks:
  - one number on every surface;
  - an IR plan behind every engine;
  - every number traced to evidence;
  - models see only the authorized schema;
  - language handled without models;
  - no new server, process or listener;
  - no copy of the data.
- **Private evaluation cases** (`insightflow eval private`): your own golden questions in
  `insightflow/eval/*.yaml`, run on your host against your data, with a local report.
- **CSV / Parquet folders** as a read-only source (`kind: files`), queried in place by an
  engine sealed to that folder.
- **Retail 4-4-5 / 4-5-4 / 5-4-4 calendars** (`retail_pattern` on a calendar). India
  projects default to the April–March fiscal year.
- **GST and settlement semantics:**
  - CGST, SGST and IGST as separate measures, and a GST treatment declared on every sales
    metric;
  - aggregator gross order value, discounts, packaging and settlement, with "aggregator
    revenue" resolved per persona;
  - payment-mode aliases (GPay → UPI);
  - optional TDS and e-invoice fields in the finance pack.

Phase 13 added dashboards and benchmarks:

- **Pinned tiles** store the question's plan, never its numbers. Each viewer sees each tile
  re-run under their own access, so one dashboard shared with managers shows every manager
  their own stores.
- **"My area" dashboards** are built from the persona's KPI set and time defaults.
- **Dashboard digests** deliver the tiles as static HTML to each recipient, again under
  their own access.
- **"How does my store rank?"** (`client.peer_benchmark`, `GET /peers/<metric>`): your own
  stores' rank buckets against at least 5 peers, with the peer median. No other store's
  name or value is shown.
- **Warm-up:** `insightflow run-job warm-cache` pre-computes persona dashboards in idle
  time under a CPU cap.

Phase 12 added extension points ([docs/guides/plugins.md](docs/guides/plugins.md)):

- **Agent tools and templates.** Tools have closed JSON Schema arguments and policy
  annotations checked on every call, and are read-only under the zero-cost profile. They
  reach data only through the governed, row-scoped query path.
- **Document loaders** with an ACL mapper, so new sources are indexed under your policy's
  roles.
- **Chart types.** Every spec is checked against the accessibility rules, and alt text is
  claim-checked.
- **YAML vocabulary dictionaries**, validated strictly.
- **Registration:** in code (`client.plugins`) or as modules in `plugins.modules`.
- **`<InsightAsk>`** now shows "Export CSV" to users allowed to export.

Phase 11 closed the remaining security and operations gaps:

- **Exports** (`client.export`, `GET /answers/<id>/export`) need a separate `can_export`
  grant. Each export re-runs the answer under the current policy, is row-capped and
  watermarked with the principal, and is audited with the SHA-256 of its data.
- **Differencing alerts:** reading a published company total and your own scope's total
  can reveal a small group of others. InsightFlow audits and alerts on that, including
  across processes (`insightflow security differencing`).
- **Alerts** are always logged and optionally sent, signed, to a webhook you own on
  loopback.
- **Document refresh** (`insightflow documents refresh`) runs in idle windows under a CPU
  cap.
- **Security report** (`make security-report`,
  [docs/eval/security-report.md](docs/eval/security-report.md)): every Part XV control is
  mapped to the tests that prove it, and those tests are run offline.

Phase 10 hardened it for production:

- **PostgreSQL and MySQL** connectors (`[postgres]` = pg8000, `[mysql]` = PyMySQL, both
  pure Python and permissively licensed). They are read-only even with a write-capable
  credential, enforce deadlines and cancellation at the server, and reconnect after an
  outage. All 12 packs' golden tests pass on PostgreSQL 14 and 18 and MySQL 9.5
  ([docs/compatibility.md](docs/compatibility.md)).
- **Fault injection** (`make fault`): processes killed mid-write and mid-migration, a
  corrupt store (refused, then `insightflow restore`), a corrupt answer cache (rebuilt), a
  source outage (clean failure, then automatic recovery) and stuck queries (ended by the
  deadline).
- **Release dry run** (`make release-dry-run`): reproducible wheel and sdist, CycloneDX
  SBOM, licence reports, zero-cost attestation and SHA256SUMS, all built offline.
- **Operations** ([docs/guides/operations.md](docs/guides/operations.md)): an opt-in
  Prometheus `/v1/metrics`, credential rotation on SIGHUP or `client.reload_secrets()` with
  `secretfile:` DSNs, and `insightflow bugreport` (a redacted bundle). T1–T4 smoke tests
  run against the profile S budget ([docs/eval/smoke-profile-s.md](docs/eval/smoke-profile-s.md)).

Phase 9 added the improvement loop and the last two topologies:

- **Feedback → fix.** Thumbs-down feedback is clustered by question shape, metric and reason
  (`insightflow feedback triage`, or Studio). Owners propose a fix: a synonym, value alias,
  verified query, versioned metric definition or clarification rule. Another owner
  approves it, and the fix activates only if a replay of the adopter corpus shows no
  regression.
- **Drift and schema changes.** `insightflow corpus replay` (weekly) alerts on accuracy
  drops, new confident-wrong answers and calibration drift. A rediscovery that removes or
  retypes columns quarantines the affected metrics, verified queries and cases.
- **Studio** (`insightflow studio`, loopback only) reviews metrics, feedback, fixes and
  drift, and can ask.
- **Browser-only profile** ([packages/browser](packages/browser/README.md)): signed,
  expiring, pre-filtered extracts answered in DuckDB-WASM with no server calls.

Phase 8 completed the one-day adoption path (XIII.2; measured in
[docs/eval/adoption-path.md](docs/eval/adoption-path.md)):

- `insightflow init` (zero-cost project skeleton) and `insightflow suggest --pack rst` (draft
  model from a domain pack, mapped onto your discovered tables).
- Browser routes for `<insight-ask>` in FastAPI (`integrations.fastapi.router`), Flask
  (`integrations.flask.blueprint`), Django (`integrations.django.urlpatterns`), Node
  (`createAskHandler`) and PHP (`InsightFlow\Endpoint`), all with the same behaviour.
- `insightflow openapi` (OpenAPI 3.1 for the sidecar), `insightflow mcp serve` (stdio MCP for
  local assistants), and scheduled digests (`insightflow run-job --due`) delivered to a file,
  a host webhook or the host mail relay. Each digest is computed under its recipient's own
  access.
- [packages/php](packages/php/README.md): dependency-free PHP client;
  [examples/](examples/shared/README.md): FastAPI, Node and PHP host apps.

Phase 7 added the drop-in UI path (XIII.2 step 8):

- **Sidecar** for non-Python backends: `IF_SIDECAR_SECRET=... insightflow sidecar --config
  insightflow.yaml` serves the same response contract over loopback, with identity only from a
  short-lived signed context token.
- **`@insightflow/sdk`** (Node >= 20, no runtime dependencies): typed and validated contract,
  token signing, streaming, and `createAskHandler` to mount a browser-facing route in Express or
  Next.js. See [packages/sdk-ts/README.md](packages/sdk-ts/README.md).
- **`@insightflow/ui`**: `<InsightAsk>` for React and `<insight-ask>` as a Web Component, with
  KPI cards, charts with a table toggle, sources, clarification chips, "how calculated" and
  feedback. Localizable (en, hi), RTL, keyboard and WCAG 2.2 AA checked, themable, no CDN.
  See [packages/ui/README.md](packages/ui/README.md).

Phase 6 added ten more domain packs (e-commerce, SaaS, finance, CRM, inventory, HR, marketing,
support, manufacturing, logistics), each YAML only and checked by golden metric tests against a
pure-Python reference; point-in-time metrics (MRR, balances, headcount) and their trends.

Phase 5 added:

- **Two-stage metrics**: repeat rate, table turnover, sales per sq ft, like-for-like growth.
- **Declared allocation** of bill amounts to items and payment modes. Breakdowns reconcile to
  the total, and the split is stated in the answer.
- **Follow-up questions**: `client.ask(..., conversation_id="c1")`, then "and last month?".
- **A guard** that never answers a nearby metric in place of the one asked about.

See [docs/PROGRESS.md](docs/PROGRESS.md), [docs/PLAN.md](docs/PLAN.md) and
[docs/DECISIONS.md](docs/DECISIONS.md).

```sh
make install        # uv sync (all extras except llama-cpp-python)
make lint test      # ruff, mypy --strict, pytest
make test-offline   # pytest with outbound network blocked at the OS level
make licences       # ZC-01 licence gate over uv.lock
make doctor         # zero-cost attestation
make eval           # golden corpus (RST + RTL) offline; fails on regressions (EV-05)
make ts-install ts-test   # TypeScript SDK + UI: node tests, bundle check, Playwright + axe
make ts-licences    # ZC-01 licence gate over the pnpm workspace
make contract-check # TS contract (schema, types, fixtures, OpenAPI) matches the pydantic models
make php-test       # PHP client unit tests
make adoption       # run and time the XIII.2 adoption path on three example hosts
make fault          # fault-injection suite (crash, migration kill, corruption, outages)
make compat         # connector compatibility matrix on local PostgreSQL / MySQL servers
make smoke          # T1-T4 smoke tests against the profile S budget
make release-dry-run  # dist/release: wheel, sdist, SBOM, licences, attestation, SHA256SUMS
make security-report  # Part XV controls -> their tests, run offline -> docs/eval/security-report.md
```

Operator CLI (see `insightflow --help`):

```sh
insightflow connect     --config insightflow.yaml --source pos    # read-only check
insightflow discover    --config insightflow.yaml --source pos    # catalog snapshot
insightflow lint        --config insightflow.yaml --source pos    # semantic model lint
insightflow compile     --config insightflow.yaml --source pos --ir query.json
insightflow metric-test --config insightflow.yaml --source pos --user owner@acme
insightflow certify     --config insightflow.yaml --metric net_sales --user owner@acme
insightflow index-values --config insightflow.yaml --source pos --user gov --role governance
insightflow ask         --config insightflow.yaml --user u1 --role store_manager "orders by outlet last week"
insightflow explain     --config insightflow.yaml --user u1 --role store_manager "why did sales drop"
insightflow audit-verify --config insightflow.yaml
insightflow backup      --config insightflow.yaml --dest /backups/catalog.db
insightflow restore     --config insightflow.yaml --from /backups/catalog.db   # stop hosts first
insightflow bugreport   --config insightflow.yaml --out bugreport.zip          # redacted, local
insightflow security differencing --config insightflow.yaml                    # exit 2 on findings
insightflow documents refresh ./docs --config insightflow.yaml --user gov --role governance
insightflow dashboard persona --config insightflow.yaml --user u1 --role store_manager
insightflow peers net_sales --config insightflow.yaml --user u1 --role store_manager
insightflow run-job warm-cache --config insightflow.yaml
insightflow eval private --config insightflow.yaml       # ./insightflow/eval/*.yaml, local report
insightflow init --kind files --dsn ./exports --locale en-IN   # CSV/Parquet folder, Apr-Mar fiscal
insightflow documents ingest ./docs/sop --config insightflow.yaml --user gov --role governance \
    --remove-missing                                              # index SOPs / policies / targets
insightflow documents list --config insightflow.yaml --user gov --role governance
insightflow pack lint rst                                         # pack lint against its fixture
insightflow pack generate rtl --size small --out ./fixtures       # seeded SQLite + DuckDB fixture
insightflow eval run --pack rst --pack rtl --out .insightflow/eval  # report.md / report.json
insightflow calibration install .insightflow/eval/calibration.json --config insightflow.yaml \
    --user gov --role governance                                  # activate fitted calibration
```

```python
from insightflow import InsightFlow, UserContext

client = InsightFlow.from_config("insightflow.yaml").open()
ctx = UserContext(
    tenant_id="acme", user_id="u-123", roles=("store_manager",), timezone="Asia/Kolkata"
)
resp = client.ask("Pichle mahine Koramangala ki bikri kitni thi?", ctx)
print(resp.status, resp.answer, resp.limitations, resp.visualizations[0]["spec"])
print(client.evidence(resp.request_id)["claims_short"].coverage)  # 1.0: every number traced

gov_ctx = UserContext(tenant_id="acme", user_id="gov-1", roles=("governance",))
client.ingest_documents(gov_ctx, "./docs/sop")  # governance role; content-hash refresh
print(client.ask("What is the discount cap?", ctx).citations[0])  # doc, version, section, quote
print(client.ask("Why did net sales drop last month?", ctx).drivers[:3])

for event in client.ask_stream("orders by city last week", ctx):
    print(event["event"])  # accepted, understanding, route, plan, query_started, kpis, chart, ...
```
