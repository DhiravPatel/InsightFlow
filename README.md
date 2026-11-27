# InsightFlow

Embeddable, zero-cost "ask your business data" framework: one `ask(question, user_context)`
call routing to cache → verified query → semantic metric → constrained text-to-SQL → document
RAG → bounded agentic planner, sharing one semantic layer, IR, policy engine, evidence model
and chart compiler.

**Status: Phase 6 (all 12 Part XVI domain packs; 10 of them declarative YAML packs).**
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

Phase 6 adds ten more domain packs (e-commerce, SaaS, finance, CRM, inventory, HR, marketing,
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
