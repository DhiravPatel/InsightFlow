"""Plugin system (IF-SYS-008) and extension points EX-01..EX-04, on a real RST environment."""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from insightflow import InsightFlow
from insightflow.agent.core import Budget, Outcome, Tools, Trace, num
from insightflow.agent.extensions import PluginError, Principal, call_tool
from insightflow.charts.compiler import PALETTE
from insightflow.errors import ConfigError, InsightFlowError
from insightflow.ir.nodes import MetricQuery, RelativeRange, TimeSpec
from insightflow.plugins import (
    ChartSpec,
    CollectionLoader,
    LoadedDocument,
    PluginRegistry,
    TemplateSpec,
    ToolCall,
    ToolSpec,
    accessibility_problems,
    base_spec,
)

HYBRID = "summarise net sales last month using the policy document"


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    e = build(load_pack("rst"), tmp_path_factory.mktemp("plugins") / "env")
    yield e
    e.close()


# -- EX-01 tools and templates ------------------------------------------------------------


def top_outlet(call: ToolCall) -> dict[str, Any]:
    q = MetricQuery(
        metrics=(call.args["metric"],),
        dimensions=("outlet",),
        time=TimeSpec(range=RelativeRange(unit="month", offset=-1)),
    )
    res = call.metric_query(q)
    rows = sorted(res.records(), key=lambda r: -float(r[call.args["metric"]] or 0))
    return {
        "outlet": str(rows[0]["outlet"]),
        "value": str(rows[0][call.args["metric"]]),
        "outlets": len(rows),
    }


TOOL = ToolSpec(
    name="top_outlet",
    description="The outlet with the highest value of a metric last month",
    args_schema={
        "type": "object",
        "properties": {"metric": {"type": "string", "pattern": "^[a-z_]+$"}},
        "required": ["metric"],
        "additionalProperties": False,
    },
    result_schema={"type": "object", "required": ["outlet", "value", "outlets"]},
    handler=top_outlet,
)


def summary_template(req: Any, tools: Tools, out: Outcome) -> None:
    metric = req.metrics[0]
    r = tools.call("top_outlet", {"metric": metric}, "policy summary")
    value = Decimal(r["value"])  # tool results are JSON; numbers stated must be evidence values
    num(out.evidence, value, f"{metric}.top")
    out.short = f"{r['outlet']} had the highest {req.label(metric).lower()} last month: {req.show(metric, value)}."
    out.full = out.short + f" {r['outlets']} outlets were compared."
    num(out.evidence, r["outlets"], "outlets")
    out.status = "answered"


TEMPLATE = TemplateSpec(
    name="policy_summary",
    description="Top outlet for a metric, for 'summarise ... policy' questions",
    matches=lambda req: "summarise" in req.question.lower() and bool(req.metrics),
    run=summary_template,
)


@pytest.fixture(scope="module")
def with_agent_plugins(env: Any) -> Any:
    env.client.plugins.add_tool(TOOL)
    env.client.plugins.add_template(TEMPLATE)
    return env


def test_plugin_template_and_tool_answer_under_policy(with_agent_plugins: Any) -> None:
    env = with_agent_plugins
    mgr = env.client.ask(HYBRID, env.principal("manager"), now=env.now)
    assert mgr.status == "answered" and mgr.route == "agentic", mgr.answer
    assert mgr.answer.split(" had ")[0] in {
        "Koramangala",
        "Indiranagar",
    }  # the manager's scope only
    assert "2 outlets were compared" in mgr.narrative.full
    vp = env.client.ask(HYBRID, env.principal("vp"), now=env.now)
    assert "5 outlets were compared" in vp.narrative.full
    ev = env.client.evidence(mgr.request_id)
    trace = ev["trace"] if "trace" in ev else ev.get("evidence", {})
    assert "plugin:top_outlet" in json.dumps(trace, default=str)
    assert not ev["claims_short"].removed_sentences  # every number traced to the tool's data


def test_policy_annotations_are_checked_per_call(env: Any) -> None:
    reg = PluginRegistry()
    reg.add_tool(ToolSpec(name="finance_only", description="x", args_schema={"type": "object", "additionalProperties": False},
                          handler=lambda c: {"ok": True}, required_roles=("finance",)))  # fmt: skip
    reg.add_tool(ToolSpec(name="needs_secret_metric", description="x", args_schema={"type": "object", "additionalProperties": False},
                          handler=lambda c: {"ok": True}, required_metrics=("net_sales", "payroll")))  # fmt: skip
    tools = tools_for(reg, roles=("area_manager",), metrics={"net_sales"})
    for name in ("finance_only", "needs_secret_metric"):
        with pytest.raises(PluginError) as e:
            call_tool(tools, name, {}, "t")
        assert e.value.code == "IF-POLICY-DENIED"
    with pytest.raises(PluginError) as e:
        call_tool(tools, "nope", {}, "t")
    assert e.value.code == "IF-PLUGIN-UNKNOWN"


def tools_for(
    reg: PluginRegistry,
    roles: tuple[str, ...] = ("x",),
    metrics: set[str] | None = None,
    budget: Budget | None = None,
) -> Tools:
    t = Tools(
        run_doc=lambda d: None,
        coverage=lambda q: None,
        retrieve=lambda *a, **k: None,
        budget=budget or Budget(),
        trace=Trace(),
    )  # type: ignore[arg-type]
    t.extensions = reg.agent
    t.principal = Principal("t", "u", roles, lambda: frozenset(metrics or set()))
    return t


def test_tool_calls_are_validated_bounded_and_traced() -> None:
    reg = PluginRegistry()
    schema = {
        "type": "object",
        "properties": {"n": {"type": "integer", "maximum": 10}},
        "required": ["n"],
        "additionalProperties": False,
    }
    reg.add_tool(ToolSpec(name="echo", description="x", args_schema=schema, handler=lambda c: {"n": c.args["n"]}, result_schema={"type": "object", "properties": {"n": {"type": "integer"}}}))  # fmt: skip
    reg.add_tool(ToolSpec(name="slow", description="x", args_schema={"type": "object", "additionalProperties": False}, handler=lambda c: time.sleep(2) or {}, timeout_s=0.2))  # fmt: skip
    reg.add_tool(ToolSpec(name="huge", description="x", args_schema={"type": "object", "additionalProperties": False}, handler=lambda c: {"x": "y" * 5000}, max_result_bytes=1024))  # fmt: skip
    reg.add_tool(ToolSpec(name="crash", description="x", args_schema={"type": "object", "additionalProperties": False}, handler=lambda c: 1 / 0))  # fmt: skip
    reg.add_tool(
        ToolSpec(
            name="weird",
            description="x",
            args_schema={"type": "object", "additionalProperties": False},
            handler=lambda c: ["not", "an", "object"],
        )
    )  # type: ignore[arg-type,return-value]
    tools = tools_for(reg)
    assert call_tool(tools, "echo", {"n": 3}, "p") == {"n": 3}
    assert tools.trace.events[-1]["tool"] == "plugin:echo" and tools.trace.events[-1]["args"] == [
        "n"
    ]
    cases = [("echo", {"n": 30}, "IF-PLUGIN-ARGS"), ("echo", {"n": 1, "extra": 1}, "IF-PLUGIN-ARGS"),
             ("slow", {}, "IF-PLUGIN-TIMEOUT"), ("huge", {}, "IF-PLUGIN-RESULT"),
             ("crash", {}, "IF-PLUGIN-FAILED"), ("weird", {}, "IF-PLUGIN-RESULT")]  # fmt: skip
    for name, args, code in cases:
        with pytest.raises(PluginError) as e:
            call_tool(tools, name, args, "p")
        assert e.value.code == code, (name, e.value.code)
        assert "ZeroDivision" not in e.value.detail or code == "IF-PLUGIN-FAILED"
    small = tools_for(reg, budget=Budget(tool_calls=1))
    call_tool(small, "echo", {"n": 1}, "p")
    with pytest.raises(InsightFlowError) as e:
        call_tool(small, "echo", {"n": 1}, "p")
    assert e.value.code == "IF-AGENT-BUDGET"


def test_registration_rules_and_side_effects() -> None:
    ok = {"type": "object", "additionalProperties": False}
    reg = PluginRegistry()
    bad = [
        ToolSpec(name="metric_query", description="x", args_schema=ok, handler=lambda c: {}),  # reserved
        ToolSpec(name="Bad-Name", description="x", args_schema=ok, handler=lambda c: {}),
        ToolSpec(name="open_schema", description="x", args_schema={"type": "object"}, handler=lambda c: {}),
        ToolSpec(name="no_desc", description=" ", args_schema=ok, handler=lambda c: {}),
        ToolSpec(name="bad_schema", description="x", args_schema={**ok, "properties": {"a": {"type": "nope"}}}, handler=lambda c: {}),
    ]  # fmt: skip
    for spec in bad:
        with pytest.raises(PluginError):
            reg.add_tool(spec)
    writer = ToolSpec(
        name="writer", description="x", args_schema=ok, handler=lambda c: {}, side_effect="writes"
    )
    with pytest.raises(PluginError) as e:
        reg.add_tool(writer)
    assert e.value.code == "IF-PLUGIN-SIDE-EFFECT"
    with pytest.raises(PluginError):
        PluginRegistry(profile="extended").add_tool(writer)  # extended still needs allow-listing
    PluginRegistry(profile="extended", allow_side_effects=frozenset({"writes"})).add_tool(writer)
    reg.add_tool(ToolSpec(name="fine", description="x", args_schema=ok, handler=lambda c: {}))
    with pytest.raises(PluginError):
        reg.add_tool(ToolSpec(name="fine", description="x", args_schema=ok, handler=lambda c: {}))
    assert reg.describe()["tools"][0]["side_effect"] == "read_only"


def test_side_effects_are_not_zero_cost(tmp_path: Path) -> None:
    from insightflow.config.loader import load_mapping

    with pytest.raises(ConfigError) as e:
        load_mapping(
            {"insightflow": {"plugins": {"allow_side_effects": ["writes"]}}}, tmp_path / "x.yaml"
        )
    assert "ZC-R10" in str(e.value) or "allow_side_effects" in str(e.value)


# -- EX-02 loaders and ACL mappers -------------------------------------------------------


def load_ticket(path: Path) -> LoadedDocument:
    doc = json.loads(path.read_text())
    return LoadedDocument((f"# {doc['subject']}\n\n{doc['body']}",), {"id": doc["id"], "title": doc["subject"], "groups": doc["groups"],
                                                                     "collection": "policy"})  # fmt: skip


def acl_from_groups(meta: Any, _path: Path) -> dict[str, Any]:
    roles = {"store-managers": "area_manager", "finance": "finance"}
    return {"roles": [roles[g] for g in meta.get("groups", []) if g in roles]}


def test_loader_and_acl_mapper(env: Any, tmp_path: Path) -> None:
    env.client.plugins.add_loader(
        CollectionLoader("tickets", (".ticket",), "kb_articles", load_ticket, acl_from_groups)
    )
    d = tmp_path / "kb"
    d.mkdir()
    (d / "refunds.ticket").write_text(json.dumps({"id": "kb_refunds", "subject": "Refund approvals", "groups": ["store-managers"],
                                                  "body": "Refunds above 500 rupees are approved by the area manager within two days."}))  # fmt: skip
    (d / "broken.ticket").write_text("{not json")
    rep = env.client.ingest_documents(env.certifier(), d)
    assert rep.count("added") == 1 and len(rep.errors) == 1 and "tickets" in rep.errors[0]
    doc = next(x for x in env.client.documents(env.certifier()) if x["doc_id"] == "kb_refunds")
    assert doc["collection"] == "kb_articles"  # the loader's category, not the file's "policy"
    q = "Who approves refunds above 500 rupees?"
    mgr = env.client.ask(q, env.principal("manager"), now=env.now)
    assert (
        mgr.status == "answered" and mgr.citations and mgr.citations[0]["doc_id"] == "kb_refunds"
    ), mgr.answer
    fl = env.client.ask(q, env.principal("frontline"), now=env.now)  # staff are not mapped
    assert not any(c["doc_id"] == "kb_refunds" for c in fl.citations)


def test_loader_validation() -> None:
    reg = PluginRegistry()
    for bad in (CollectionLoader("x1", (".md",), "kb_articles", load_ticket),  # built-in suffix
                CollectionLoader("x2", (".ok",), "hr_secrets", load_ticket),   # not an IR collection
                CollectionLoader("X3", (".ok",), "kb_articles", load_ticket)):  # fmt: skip
        with pytest.raises(InsightFlowError):
            reg.add_loader(bad)
    ld = CollectionLoader(
        "acl_bad",
        (".bad",),
        "kb_articles",
        lambda p: LoadedDocument(("text",)),
        lambda m, p: {"everyone": True},
    )
    import tempfile

    f = Path(tempfile.mkdtemp()) / "a.bad"
    f.write_text("x")
    with pytest.raises(InsightFlowError, match="unknown keys"):
        ld.extract(f)


# -- EX-03 charts --------------------------------------------------------------------------


def dot_chart(res: Any, ctx: Any) -> dict[str, Any]:
    metric = res.metric_columns[0]
    dim = next(c.name for c in res.output if c.role == "dimension")
    values = [{dim: str(r[dim]), metric: float(r[metric] or 0)} for r in res.records()]
    spec = base_spec(ctx, "dot", f"Net sales by outlet, {ctx.title_window}", [metric], values)
    spec |= {
        "mark": "point",
        "encoding": {
            "y": {"field": dim, "type": "nominal"},
            "x": {"field": metric, "type": "quantitative"},
        },
    }
    return spec


def one_dim(res: Any) -> bool:
    return hasattr(res, "output") and sum(1 for c in res.output if c.role == "dimension") == 1


def test_plugin_chart_passes_accessibility_or_is_dropped(env: Any) -> None:
    reg = env.client.plugins
    reg.add_chart(
        ChartSpec(
            "dot",
            one_dim,
            dot_chart,
            lambda res, ctx: "A dot chart of net sales for each outlet.",
            prefer=True,
        )
    )
    loud = lambda res, ctx: dot_chart(res, ctx) | {"title": "Amazing outlets!"}  # noqa: E731
    reg.add_chart(ChartSpec("loud", one_dim, loud, lambda res, ctx: "A chart."))

    def off_palette(res: Any, ctx: Any) -> dict[str, Any]:
        return dot_chart(res, ctx) | {"config": {"range": {"category": ["#ff0000", "#00ff00"]}}}

    reg.add_chart(ChartSpec("garish", one_dim, off_palette, lambda res, ctx: "A chart."))
    reg.add_chart(
        ChartSpec(
            "liar", one_dim, dot_chart, lambda res, ctx: "Net sales were 98765432 last month."
        )
    )
    reg.add_chart(ChartSpec("crashy", one_dim, lambda res, ctx: 1 / 0, lambda res, ctx: "x"))
    r = env.client.ask("net sales by outlet last month", env.principal("vp"), now=env.now)
    shapes = [v["shape"] for v in r.visualizations]
    assert shapes[0] == "plugin:dot" and "S3" in shapes  # preferred plugin first; built-in kept
    assert not {"plugin:loud", "plugin:garish", "plugin:liar", "plugin:crashy"} & set(shapes)
    dot = r.visualizations[0]
    assert (
        dot["alt_text"] == "A dot chart of net sales for each outlet."
        and dot["spec"]["description"] == dot["alt_text"]
    )
    assert accessibility_problems(dot) == []
    assert dot["spec"]["config"]["range"]["category"] == list(PALETTE)


def test_accessibility_rules() -> None:
    good = {"spec": {"$schema": "https://vega.github.io/schema/vega-lite/v5.json", "mark": "bar", "title": "Orders by outlet",
                     "description": "Bars of orders.", "config": {"range": {"category": list(PALETTE)}}, "data": {"values": []},
                     "usermeta": {"shape": "x", "metric_ids": [], "period": "", "certified": True, "badge": None}}}  # fmt: skip
    assert accessibility_problems(good) == []
    for patch, needle in (({"$schema": "https://vega.github.io/schema/vega/v5.json"}, "Vega-Lite v5"),
                          ({"title": "Great!"}, "evaluative"), ({"description": ""}, "description"),
                          ({"data": {"url": "https://x/data.csv"}}, "data"), ({"data": {"values": [{}] * 501}}, "at most"),
                          ({"usermeta": {}}, "usermeta"), ({"mark": None, "layer": None}, None)):  # fmt: skip
        spec = {k: v for k, v in (good["spec"] | patch).items() if v is not None}
        found = accessibility_problems({"spec": spec})
        assert found, patch
        if needle:
            assert any(needle in f for f in found), (patch, found)


# -- module loading ------------------------------------------------------------------------


def test_plugins_load_from_config_modules(env: Any, tmp_path: Path) -> None:
    pkg = tmp_path / "plugmods"
    pkg.mkdir()
    (pkg / "if_demo_plugin.py").write_text(
        "from insightflow.plugins import ToolSpec\n"
        "def register(reg):\n"
        "    reg.add_tool(ToolSpec(name='demo_tool', description='demo', handler=lambda c: {},\n"
        "                          args_schema={'type': 'object', 'additionalProperties': False}))\n"
    )
    (pkg / "if_bad_plugin.py").write_text("x = 1\n")
    sys.path.insert(0, str(pkg))
    try:
        for mods, ok in (
            (["if_demo_plugin"], True),
            (["if_bad_plugin"], False),
            (["if_missing_plugin"], False),
        ):
            doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
            doc["insightflow"]["plugins"] = {"modules": mods}
            doc["insightflow"]["metadata"]["path"] = str(tmp_path / f"{mods[0]}.db")
            doc["insightflow"]["cache"]["max_mb"] = 0
            cfg = tmp_path / f"{mods[0]}.yaml"
            cfg.write_text(yaml.safe_dump(doc))
            if ok:
                c = InsightFlow.from_config(cfg).open()
                try:
                    assert c.plugins.describe()["modules"] == ["if_demo_plugin"]
                    assert [t["name"] for t in c.plugins.describe()["tools"]] == ["demo_tool"]
                    c.reload()  # modules are not imported twice
                    assert c.plugins.describe()["modules"] == ["if_demo_plugin"]
                finally:
                    c.close()
            else:
                with pytest.raises(InsightFlowError) as e:
                    InsightFlow.from_config(cfg).open()
                assert e.value.code == "IF-PLUGIN-LOAD"
    finally:
        sys.path.remove(str(pkg))
    from insightflow.config.loader import load_mapping

    with pytest.raises(ConfigError):
        load_mapping(
            {"insightflow": {"plugins": {"modules": ["not a module; rm -rf"]}}}, tmp_path / "y.yaml"
        )


# -- EX-04 dictionaries --------------------------------------------------------------------


def test_tenant_dictionary_yaml_end_to_end(env: Any, tmp_path: Path) -> None:
    from insightflow.normalize.normalizer import LexiconError, load_lexicon

    d = tmp_path / "slang.yaml"
    d.write_text("version: 1\ndescription: restaurant slang\nreplacements:\n  galla: net sales\n")
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    doc["insightflow"]["normalizer"] = {"tenant_dictionaries": [str(d)]}
    doc["insightflow"]["metadata"]["path"] = str(tmp_path / "dict.db")
    doc["insightflow"]["cache"]["max_mb"] = 0
    cfg = tmp_path / "dict.yaml"
    cfg.write_text(yaml.safe_dump(doc))
    env.client.backup(tmp_path / "dict.db")
    c = InsightFlow.from_config(cfg).open()
    try:
        slang = c.ask("galla last month", env.principal("vp"), now=env.now)
        plain = c.ask("net sales last month", env.principal("vp"), now=env.now)
        assert slang.status == "answered" and slang.data.rows == plain.data.rows
    finally:
        c.close()
    for text, needle in (("replacements: [a, b]\n", "replacements"), ("slang: {x: y}\n", "unknown keys"),
                         ("negations: {no: 1}\n", "negations"), ("- not a mapping\n", "mapping")):  # fmt: skip
        d.write_text(text)
        with pytest.raises(LexiconError, match=needle):
            load_lexicon(tenant=[d])


def test_attestation_lists_plugin_modules(tmp_path: Path) -> None:
    from insightflow.config.attestation import build_attestation, render_text
    from insightflow.config.loader import load_mapping

    plain = build_attestation(load_mapping({"insightflow": {}}, tmp_path / "a.yaml"))
    withp = build_attestation(
        load_mapping(
            {"insightflow": {"plugins": {"modules": ["acme.if_plugins"]}}}, tmp_path / "b.yaml"
        )
    )
    assert plain.plugins == () and withp.plugins == ("acme.if_plugins",)
    assert withp.zero_cost_ok and "acme.if_plugins" in render_text(withp)
    assert withp.attestation_hash != plain.attestation_hash
