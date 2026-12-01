"""Semantic model lint and resolution (SM-01, SM-02, SM-03, VI-01, ACC-M11, ACC-M22, ACC-M23).

``resolve(model, catalog)`` returns a :class:`ResolvedModel` whose metrics have parsed
expressions, a base entity and component lists, or raises :class:`SemanticModelError`
listing *every* error. Warnings never block loading; errors always do.

Certification (SM-01, ADR-004): ``certified: true`` in YAML is a *request*. Lint refuses a
request that lacks an owner, a time column, an explicit ``additive`` flag or three golden
tests. Whether a metric is actually certified is decided by an approval record in the
metadata store after its golden tests pass (``insightflow.verify.metric_tests``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from insightflow.catalog.connectors.base import CatalogSnapshot
from insightflow.errors import SemanticModelError
from insightflow.semantic.expressions import (
    ColumnRef,
    ParsedExpression,
    ParsedFormula,
    parse_column_ref,
    parse_expression,
    parse_formula,
)
from insightflow.semantic.joins import JoinGraph
from insightflow.semantic.model import ATOMIC_TYPES, Metric, SemanticModel

MIN_GOLDEN_TESTS = 3
_MAX_DERIVED_DEPTH = 4


_SALES_WORDS = re.compile(r"\b(sales|revenue|turnover|gmv|order value|bookings)\b")


@dataclass(frozen=True, slots=True)
class ResolvedMetric:
    metric: Metric
    base_entity: str | None  # None for ratio/derived
    expression: ParsedExpression | None
    filters: tuple[ParsedExpression, ...]
    formula: ParsedFormula | None
    time_column: ColumnRef | None
    distinct_key: ColumnRef | None
    components: tuple[str, ...]  # metric ids for ratio / derived
    entities: frozenset[str]
    #: per_entity keys / having column, cohort column (empty when not used).
    entity_keys: tuple[ColumnRef, ...] = ()
    having: ColumnRef | None = None
    cohort_column: ColumnRef | None = None
    #: (target entity, weight column, share filters) per declared allocation.
    allocations: tuple[tuple[str, ColumnRef, tuple[ParsedExpression, ...], str], ...] = ()
    duration: tuple[ColumnRef, ColumnRef] | None = None
    #: (valid_from, valid_to | None, snapshot_date) - exactly one of the styles is set.
    snapshot: tuple[ColumnRef | None, ColumnRef | None, ColumnRef | None] | None = None

    @property
    def atomic(self) -> bool:
        return self.metric.type in ATOMIC_TYPES


@dataclass(frozen=True, slots=True)
class LintIssue:
    severity: str  # "error" | "warning"
    rule: str
    where: str
    message: str

    def __str__(self) -> str:
        return f"{self.severity.upper()} [{self.rule}] {self.where}: {self.message}"


@dataclass(frozen=True, slots=True)
class ResolvedModel:
    model: SemanticModel
    metrics: dict[str, ResolvedMetric]
    graph: JoinGraph
    #: normalized term -> metric/dimension ids it may mean (SM-02 clarification rules).
    clarification_rules: dict[str, tuple[str, ...]]
    #: normalized term -> single target id.
    vocabulary: dict[str, str]
    warnings: tuple[LintIssue, ...] = field(default_factory=tuple)


def normalize_term(term: str) -> str:
    return re.sub(r"\s+", " ", term.strip().casefold())


class _Lint:
    def __init__(self, model: SemanticModel, catalog: CatalogSnapshot | None) -> None:
        self.m = model
        self.catalog = catalog
        self.issues: list[LintIssue] = []
        self.entities = {e.id: e for e in model.entities}

    def err(self, rule: str, where: str, msg: str) -> None:
        self.issues.append(LintIssue("error", rule, where, msg))

    def warn(self, rule: str, where: str, msg: str) -> None:
        self.issues.append(LintIssue("warning", rule, where, msg))

    # -- references -------------------------------------------------------------------

    def check_column(self, ref: ColumnRef, where: str) -> bool:
        ent = self.entities.get(ref.entity)
        if ent is None:
            self.err("REF", where, f"unknown entity {ref.entity!r} in {ref}")
            return False
        if self.catalog is not None:
            table = self.catalog.table(ent.table)
            if table is None:
                self.err("CATALOG", where, f"table {ent.table!r} (entity {ent.id}) not in catalog")
                return False
            if ref.column not in {c.name for c in table.columns}:
                self.err("CATALOG", where, f"column {ref} not found in table {ent.table!r}")
                return False
        return True

    def catalog_pii(self, ref: ColumnRef) -> str | None:
        ent = self.entities.get(ref.entity)
        if self.catalog is None or ent is None:
            return None
        table = self.catalog.table(ent.table)
        col = next((c for c in table.columns if c.name == ref.column), None) if table else None
        return (col.pii_class or ("free_text" if col.free_text else None)) if col else None

    def parse(self, text: str, where: str, *, predicate: bool = False) -> ParsedExpression | None:
        try:
            parsed = parse_expression(text, predicate=predicate, where=where)
        except SemanticModelError as exc:
            self.err("SM-EXPR", where, exc.detail)
            return None
        ok = all([self.check_column(c, where) for c in sorted(parsed.columns, key=str)])
        return parsed if ok else None

    def colref(self, text: str, where: str) -> ColumnRef | None:
        try:
            ref = parse_column_ref(text, where=where)
        except SemanticModelError as exc:
            self.err("REF", where, exc.detail)
            return None
        return ref if self.check_column(ref, where) else None

    # -- sections ---------------------------------------------------------------------

    def run(self) -> ResolvedModel:
        m = self.m
        if self.catalog is not None:
            for e in m.entities:
                table = self.catalog.table(e.table)
                if table is None:
                    self.err("CATALOG", f"entity {e.id}", f"table {e.table!r} not in catalog")
                elif e.key not in {c.name for c in table.columns}:
                    self.err("CATALOG", f"entity {e.id}", f"key column {e.key!r} not in {e.table}")
        for j in m.joins:
            for side in (j.left, j.right):
                self.colref(side, f"join {j.id}")
            if j.status == "unreviewed":
                self.warn(
                    "JOIN", f"join {j.id}", "join is unreviewed; answers using it carry a warning"
                )
        graph = JoinGraph(m)
        cal_ids = {c.id for c in m.calendars}
        resolved: dict[str, ResolvedMetric] = {}
        for metric in m.metrics:
            r = self.metric(metric, graph, cal_ids)
            if r is not None:
                resolved[metric.id] = r
        self.components(resolved)
        self.dimensions(graph, resolved)
        rules, vocab = self.synonyms()
        self.golden()
        errors = [i for i in self.issues if i.severity == "error"]
        if errors:
            raise SemanticModelError(
                f"semantic model {m.semantic_model.id!r} has {len(errors)} error(s)",
                issues=tuple(str(i) for i in self.issues if i.severity == "error"),
            )
        warnings = tuple(i for i in self.issues if i.severity == "warning")
        return ResolvedModel(m, resolved, graph, rules, vocab, warnings)

    def metric(self, metric: Metric, graph: JoinGraph, cal_ids: set[str]) -> ResolvedMetric | None:
        where = f"metric {metric.id}"
        n_errors = len(self.issues)
        expr = formula = None
        if metric.type == "derived":
            try:
                formula = parse_formula(metric.expression or "", where=where)
            except SemanticModelError as exc:
                self.err("SM-EXPR", where, exc.detail)
        elif metric.expression is not None:
            expr = self.parse(metric.expression, where)
        filters = tuple(
            f
            for f in (self.parse(t, f"{where} filter", predicate=True) for t in metric.filters)
            if f is not None
        )
        time_col = self.colref(metric.time.column, f"{where} time") if metric.time else None
        distinct = (
            self.colref(metric.distinct_key, f"{where} distinct_key")
            if metric.distinct_key
            else None
        )
        pe = metric.per_entity
        entity_keys = tuple(
            k
            for k in (self.colref(t, f"{where} per_entity key") for t in (pe.keys if pe else ()))
            if k is not None
        )
        having = (
            self.colref(pe.having_distinct, f"{where} per_entity having")
            if pe and pe.having_distinct
            else None
        )
        cohort_col = self.colref(metric.cohort.column, f"{where} cohort") if metric.cohort else None
        allocations = []
        for a in metric.allocate:
            w = self.colref(a.weight, f"{where} allocate weight")
            fl = tuple(
                x
                for x in (
                    self.parse(t, f"{where} allocate filter", predicate=True) for t in a.filters
                )
                if x is not None
            )
            if a.to not in self.entities:
                self.err("REF", where, f"allocate target {a.to!r} is not an entity")
            elif w is not None and w.entity != a.to:
                self.err("SM-ALLOC", where, f"allocation weight must be a column of {a.to}")
            elif w is not None:
                allocations.append((a.to, w, fl, a.label))
        dur = None
        if metric.duration is not None:
            a_ = self.colref(metric.duration.start, f"{where} duration start")
            b_ = self.colref(metric.duration.end, f"{where} duration end")
            dur = (a_, b_) if a_ is not None and b_ is not None else None
        snap = None
        if metric.snapshot is not None:
            sn = metric.snapshot
            snap = tuple(
                self.colref(c, f"{where} snapshot") if c else None
                for c in (sn.valid_from, sn.valid_to, sn.snapshot_date)
            )
        if ((pe and pe.per_day) or metric.time_shift_days) and metric.time is None:
            self.err("SM-TIME", where, "per_day and time_shift_days need a time column")
        if metric.calendar is not None and metric.calendar not in cal_ids:
            self.err("REF", where, f"unknown calendar {metric.calendar!r}")

        components: tuple[str, ...] = ()
        if metric.type == "ratio":
            components = (metric.numerator or "", metric.denominator or "")
        elif formula is not None:
            components = tuple(sorted(formula.metrics))

        base: str | None = None
        entities: set[str] = set()
        if metric.type in ATOMIC_TYPES:
            for p in (expr, *filters):
                if p is not None:
                    entities |= p.entities
            for c in (
                time_col,
                distinct,
                having,
                cohort_col,
                *entity_keys,
                *(dur or ()),
                *(snap or ()),
            ):
                if c is not None:
                    entities.add(c.entity)
            base = metric.entity or (time_col.entity if time_col else None)
            if base is None and expr is not None and len(expr.entities) == 1:
                base = next(iter(expr.entities))
            if base is None and distinct is not None:
                base = distinct.entity
            if base is None:
                self.err("SM-BASE", where, "cannot determine the base entity; set `entity:`")
            elif base not in self.entities:
                self.err("REF", where, f"unknown entity {base!r}")
            else:
                entities.add(base)
                for target in sorted(entities - {base}):
                    path = graph.path(base, target)
                    if path is None:
                        self.err("SM-JOIN", where, f"no join path from {base} to {target}")
                    elif (
                        path.fanout
                        and metric.type not in ("count_distinct", "min", "max")
                        and (pe is None)
                    ):  # per_entity takes MAX / COUNT DISTINCT per entity: no double counting
                        self.err(
                            "ACC-M08",
                            where,
                            f"reaching {target} from {base} fans out rows (joins "
                            f"{[s.join_id for s in path.steps]}); {metric.type} would double count",
                        )
        if (
            base is not None
            and expr is not None
            and metric.type in ("sum", "avg", "count")
            and pe is None  # per_entity takes the attribute once per entity (MAX)
        ):
            # ACC-M08: summing a column of an entity joined many-to-one repeats its value once
            # per base row. Aggregated columns must live on the base entity (or one-to-one).
            for ent in sorted(expr.entities - {base}):
                path = graph.path(base, ent)
                if (
                    path is not None
                    and any(s.join_id for s in path.steps)
                    and not all(self._one_to_one(s.join_id) for s in path.steps)
                ):
                    self.err(
                        "ACC-M08",
                        where,
                        f"{metric.type} over columns of {ent} with base {base} repeats each {ent} "
                        f"value once per {base} row; use entity {ent} or an expression on {base}",
                    )
        # SM-01 certification prerequisites.
        missing = []
        if not metric.owner:
            missing.append("owner")
        if metric.type in ATOMIC_TYPES and metric.time is None:
            missing.append("time column")
        if metric.additive is None:
            missing.append("explicit `additive`")
        tests = [t for t in self.m.golden_tests if t.metric == metric.id]
        declared = set(metric.golden_tests)
        unknown_tests = declared - {t.id for t in self.m.golden_tests}
        if unknown_tests:
            self.err("REF", where, f"golden_tests not defined: {sorted(unknown_tests)}")
        if len(tests) < MIN_GOLDEN_TESTS:
            missing.append(f">= {MIN_GOLDEN_TESTS} golden tests (has {len(tests)})")
        if missing:
            if metric.certified:
                self.err(
                    "SM-01", where, "cannot request certification; missing " + ", ".join(missing)
                )
            else:
                self.warn(
                    "SM-01", where, "draft metric; before certification add " + ", ".join(missing)
                )
        if metric.type in ("ratio", "derived") and metric.additive:
            self.err("ACC-M23", where, f"{metric.type} metrics are not additive")
        words = " ".join([metric.id.replace("_", " "), metric.label, *metric.synonyms]).lower()
        num = self.m.metric(metric.numerator) if metric.numerator else None
        if (
            metric.unit == "currency"
            and metric.tax_treatment is None
            and (
                _SALES_WORDS.search(words)
                # an average of a taxed amount (ATV = net_sales / transactions) inherits it
                or (num is not None and num.tax_treatment in ("included", "excluded"))
                or (num is not None and _SALES_WORDS.search(num.id.replace("_", " ")))
            )
        ):
            self.warn(
                "TX-01",
                where,
                "sales/revenue metric should declare tax_treatment (GST included or excluded)",
            )
        if len(self.issues) > n_errors and any(
            i.severity == "error" for i in self.issues[n_errors:]
        ):
            return None
        return ResolvedMetric(
            metric,
            base,
            expr,
            filters,
            formula,
            time_col,
            distinct,
            components,
            frozenset(entities),
            entity_keys,
            having,
            cohort_col,
            tuple(allocations),
            dur,
            snap,  # type: ignore[arg-type]
        )

    def _one_to_one(self, join_id: str) -> bool:
        return any(j.id == join_id and j.cardinality == "one_to_one" for j in self.m.joins)

    def components(self, resolved: dict[str, ResolvedMetric]) -> None:
        def depth(mid: str, seen: tuple[str, ...]) -> int:
            if mid in seen:
                self.err(
                    "SM-CYCLE", f"metric {seen[0]}", f"cycle through {' -> '.join((*seen, mid))}"
                )
                return 99
            r = resolved.get(mid)
            if r is None or not r.components:
                return 0
            return 1 + max(depth(c, (*seen, mid)) for c in r.components)

        for mid, r in sorted(resolved.items()):
            for c in r.components:
                if self.m.metric(c) is None:
                    self.err("REF", f"metric {mid}", f"unknown component metric {c!r}")
            if r.components and all(self.m.metric(c) for c in r.components):
                if depth(mid, ()) > _MAX_DERIVED_DEPTH:
                    self.err(
                        "SM-DEPTH",
                        f"metric {mid}",
                        f"derived nesting deeper than {_MAX_DERIVED_DEPTH}",
                    )
                self.units(r)

    def units(self, r: ResolvedMetric) -> None:
        """ACC-M11: + and - must combine the same unit and currency."""
        if r.formula is None:
            return
        from sqlglot import exp

        def unit_of(node: exp.Expr) -> tuple[str, str | None] | None:
            if isinstance(node, exp.Column):
                m = self.m.metric(node.name)
                return (m.unit, m.currency) if m else None
            if isinstance(node, exp.Paren | exp.Neg | exp.Abs | exp.Round):
                return unit_of(node.this)
            if isinstance(node, exp.Add | exp.Sub):
                a, b = unit_of(node.this), unit_of(node.expression)
                if a and b and a != b:
                    self.err(
                        "ACC-M11",
                        f"metric {r.metric.id}",
                        f"cannot add/subtract {a[0]}{'/' + a[1] if a[1] else ''} and "
                        f"{b[0]}{'/' + b[1] if b[1] else ''}",
                    )
                return a or b
            return None

        unit_of(r.formula.ast)

    def dimensions(self, graph: JoinGraph, resolved: dict[str, ResolvedMetric]) -> None:
        for d in self.m.dimensions:
            where = f"dimension {d.id}"
            col = self.colref(d.column, where)
            key = self.colref(d.key, f"{where} key") if d.key else None
            if col and key and col.entity != key.entity:
                self.err("REF", where, "key must be on the same entity as column")
            if d.indexable and (d.pii or d.free_text):
                self.err("VI-01", where, "PII or free-text dimensions cannot be indexable")
            for alias in d.scope_aliases:
                other = self.m.dimension(alias)
                if other is None:
                    self.err("REF", where, f"scope alias {alias!r} is not a dimension")
                elif other.type != d.type or other.pii:
                    self.err(
                        "SM-SCOPE",
                        where,
                        f"scope alias {alias!r} must be a non-PII {d.type} dimension",
                    )
            if col and d.indexable and not d.pii:
                flagged = self.catalog_pii(col)
                if flagged:
                    self.err(
                        "VI-01",
                        where,
                        f"catalog classifies {col} as {flagged}; mark pii/free_text "
                        "or not indexable",
                    )
            reachable = col is not None and any(
                graph.path(r.base_entity, col.entity) for r in resolved.values() if r.base_entity
            )
            if col and resolved and not reachable:
                self.warn("SM-JOIN", where, f"no metric can reach entity {col.entity}")

    def synonyms(self) -> tuple[dict[str, tuple[str, ...]], dict[str, str]]:
        targets: dict[str, set[str]] = {}

        def add(terms: Iterable[str], target: str) -> None:
            for t in terms:
                n = normalize_term(t)
                if n:
                    targets.setdefault(n, set()).add(target)

        for mt in self.m.metrics:
            add((mt.id.replace("_", " "), mt.label, *mt.synonyms), mt.id)
        for d in self.m.dimensions:
            add((d.id.replace("_", " "), *([d.label] if d.label else []), *d.synonyms), d.id)
        for g in self.m.glossary:
            target = g.maps_to.metric or g.maps_to.dimension or ""
            if self.m.metric(target) is None and self.m.dimension(target) is None:
                self.err("REF", f"glossary {g.term!r}", f"maps to unknown id {target!r}")
            add((g.term,), target)
        ambiguous = {normalize_term(t) for t in self.m.ambiguous_terms}
        rules: dict[str, tuple[str, ...]] = {}
        vocab: dict[str, str] = {}
        for term, ids in sorted(targets.items()):
            if len(ids) > 1:
                if term in ambiguous:
                    rules[term] = tuple(sorted(ids))
                else:
                    self.err(
                        "SM-02",
                        f"term {term!r}",
                        f"maps to {sorted(ids)}; list it under ambiguous_terms to ask a "
                        "clarifying question instead of picking one",
                    )
            else:
                vocab[term] = next(iter(ids))
        for term in sorted(ambiguous - set(rules)):
            self.warn("SM-02", f"term {term!r}", "listed as ambiguous but maps to one target")
        return rules, vocab

    def golden(self) -> None:
        from datetime import date, datetime

        for t in self.m.golden_tests:
            where = f"golden_test {t.id}"
            if self.m.metric(t.metric) is None:
                self.err("REF", where, f"unknown metric {t.metric!r}")
            for d in (*t.dimensions, *(f.dimension for f in t.filters)):
                if self.m.dimension(d) is None:
                    self.err("REF", where, f"unknown dimension {d!r}")
            if t.time is not None:
                for v in (t.time.start, t.time.end):
                    try:
                        (datetime if "T" in v or " " in v else date).fromisoformat(v)
                    except ValueError:
                        self.err("REF", where, f"invalid ISO date/time {v!r}")


def resolve(model: SemanticModel, catalog: CatalogSnapshot | None = None) -> ResolvedModel:
    return _Lint(model, catalog).run()
