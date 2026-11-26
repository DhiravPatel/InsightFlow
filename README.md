# InsightFlow

Embeddable, zero-cost "ask your business data" framework: one `ask(question, user_context)`
call routing to cache → verified query → semantic metric → constrained text-to-SQL → document
RAG → bounded agentic planner, sharing one semantic layer, IR, policy engine, evidence model
and chart compiler.

**Status: Phase 2 (governed question pipeline).** `client.ask(question, user_context)` answers
English, Hinglish and Hindi questions over certified metrics with no model: normalizer → Tier 0
parser → value index → verified queries → router (R1–R13) → policy-scoped compile → execution →
deterministic answer + response contract v2, cached and audited. Diagnostic, projection,
document and table-SQL questions are routed and answered `unsupported` until their engines
exist. See
[docs/PROGRESS.md](docs/PROGRESS.md), [docs/PLAN.md](docs/PLAN.md) and
[docs/DECISIONS.md](docs/DECISIONS.md).

```sh
make install        # uv sync (all extras except llama-cpp-python)
make lint test      # ruff, mypy --strict, pytest
make test-offline   # pytest with outbound network blocked at the OS level
make licences       # ZC-01 licence gate over uv.lock
make doctor         # zero-cost attestation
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
```

```python
from insightflow import InsightFlow, UserContext

client = InsightFlow.from_config("insightflow.yaml").open()
ctx = UserContext(
    tenant_id="acme", user_id="u-123", roles=("store_manager",), timezone="Asia/Kolkata"
)
resp = client.ask("Pichle mahine Koramangala ki bikri kitni thi?", ctx)
print(resp.status, resp.answer, resp.limitations)
```
