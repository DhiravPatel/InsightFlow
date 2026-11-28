# Writing InsightFlow plugins

For developers extending InsightFlow inside their own backend. Plugins run in-process, and
the engine stays in control of everything they touch.

| You want to | Register | Spec |
|---|---|---|
| Give the analysis agent a new capability | a tool and a template that uses it | EX-01 |
| Index documents from a new source or format | a loader and an ACL mapper | EX-02 |
| Show a new kind of chart | a chart type | EX-03 |
| Teach the parser your vocabulary | a YAML dictionary (no code) | EX-04 |

## Registering

From code, on an open client:

```python
client = InsightFlow.from_config("insightflow.yaml").open()
client.plugins.add_tool(MY_TOOL)
```

Or from config, so every process that opens the client gets them:

```yaml
plugins:
  modules: [acme.insightflow_plugins]   # each module defines register(registry)
```

```python
# acme/insightflow_plugins.py
from insightflow.plugins import ToolSpec, TemplateSpec

def register(reg):
    reg.add_tool(TOP_OUTLET)
    reg.add_template(SUMMARY)
```

If a listed module cannot be imported, has no `register`, or raises, `open()` fails with
`IF-PLUGIN-LOAD`. `client.plugins.describe()` and `insightflow doctor --zero-cost` list what is
loaded.

## Tools and templates (EX-01)

```python
from insightflow.ir.nodes import MetricQuery, RelativeRange, TimeSpec
from insightflow.plugins import ToolSpec, TemplateSpec

def top_outlet(call):                       # call.args are already schema-validated
    q = MetricQuery(metrics=(call.args["metric"],), dimensions=("outlet",),
                    time=TimeSpec(range=RelativeRange(unit="month", offset=-1)))
    res = call.metric_query(q)              # policy-scoped for the asking user
    best = max(res.records(), key=lambda r: r[call.args["metric"]] or 0)
    return {"outlet": str(best["outlet"]), "value": str(best[call.args["metric"]])}

TOP_OUTLET = ToolSpec(
    name="top_outlet",
    description="The outlet with the highest value of a metric last month",
    args_schema={"type": "object", "additionalProperties": False,
                 "properties": {"metric": {"type": "string"}}, "required": ["metric"]},
    handler=top_outlet,
    required_metrics=(),                    # optional policy annotations
)
```

A template decides when to run and writes the answer. Register every number it states:

```python
from decimal import Decimal
from insightflow.agent.core import num

def summary(req, tools, out):
    r = tools.call("top_outlet", {"metric": req.metrics[0]}, "summary")
    value = Decimal(r["value"])
    num(out.evidence, value, "top")         # without this, the claim checker removes the number
    out.short = f"{r['outlet']} led {req.label(req.metrics[0])}: {req.show(req.metrics[0], value)}."
    out.status = "answered"

SUMMARY = TemplateSpec("policy_summary", "Top outlet summary",
                       matches=lambda req: "summarise" in req.question.lower(), run=summary)
```

**What the engine enforces on every tool call:**
- **Arguments:** validated against `args_schema`; extra keys are rejected.
- **Policy annotations:** `required_roles` and `required_metrics` are checked against the
  asking user's current grants.
- **Data access:** only `call.metric_query`, under the user's row scope and with the query
  budget spent. A handler gets no connector, store or policy engine.
- **Bounds:** a timeout (`timeout_s`, default 5 s); the result must be a JSON object of at
  most `max_result_bytes`.
- **Budget and trace:** each call spends the agent's tool-call budget and is recorded in the
  trace, with argument names only.
- **Side effects:** only `side_effect="read_only"` tools are accepted under the zero-cost
  profile.

**Templates run only for questions the router sends to the agent:**
- questions about why something changed (L6);
- projections (L7);
- data-plus-document questions (L8);
- briefs.

They are tried after the built-in templates decline.

## Document loaders (EX-02)

```python
from insightflow.plugins import CollectionLoader, LoadedDocument

def load(path):
    t = json.loads(path.read_text())
    return LoadedDocument((f"# {t['subject']}\n\n{t['body']}",),
                          {"id": t["id"], "title": t["subject"], "groups": t["groups"]})

def acl(meta, path):                        # source groups -> policy roles
    return {"roles": [{"store-managers": "area_manager"}[g] for g in meta["groups"]
                      if g == "store-managers"]}

client.plugins.add_loader(CollectionLoader("tickets", (".ticket",), "kb_articles", load, acl))
client.ingest_documents(gov, "./kb")        # or: insightflow documents refresh ./kb ...
```

- **Collection:** documents land in the loader's collection, one of `policy`, `sop`,
  `contract`, `targets`, `board_pack`, `meeting_notes`, `product_docs` or `kb_articles`.
  The file's own metadata cannot move a document into another collection.
- **ACL:** the ACL mapper decides who may read each document. An empty result means only the
  collection grants in your policy apply.
- **Failures:** a loader exception is reported as one file error; the rest of the sync goes
  on.

## Chart types (EX-03)

```python
from insightflow.plugins import ChartSpec, base_spec

def build(res, ctx):
    metric = res.metric_columns[0]
    dim = next(c.name for c in res.output if c.role == "dimension")
    values = [{dim: str(r[dim]), metric: float(r[metric] or 0)} for r in res.records()]
    spec = base_spec(ctx, "dot", f"Net sales by outlet, {ctx.title_window}", [metric], values)
    return spec | {"mark": "point", "encoding": {
        "y": {"field": dim, "type": "nominal"}, "x": {"field": metric, "type": "quantitative"}}}

client.plugins.add_chart(ChartSpec(
    "dot", matches=lambda res: len([c for c in res.output if c.role == "dimension"]) == 1,
    build=build, describe=lambda res, ctx: "A dot chart of net sales for each outlet.",
    prefer=True))
```

Each spec your plugin builds is checked every time, and is dropped if any check fails:
- Vega-Lite v5, with a mark or composition;
- a factual title with no evaluative words, and a description;
- the colour-blind-safe palette (`base_spec` sets it);
- at most 500 embedded rows, and no data URLs;
- provenance in `usermeta` (`base_spec` sets it);
- alt text whose every number traces to the result.

When a plugin chart is dropped, the built-in chart and the data table are always still
there. Use `insightflow.plugins.accessibility_problems(vis)` in your own tests.

## Dictionaries (EX-04)

```yaml
# slang.yaml, listed under normalizer.tenant_dictionaries (or pack_dictionaries)
version: 1
description: restaurant floor slang
replacements:
  galla: net sales
  kot: kitchen order ticket
negations: [nahi]
```

- **Precedence:** tenant over pack over built-in.
- **Allowed keys:** only `version`, `description`, `replacements`, `negations` and
  `devanagari`.
- **Values:** strings of at most 80 characters.
- **Negations:** negation words are never rewritten.
