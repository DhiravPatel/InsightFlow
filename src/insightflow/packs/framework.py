"""Domain pack framework (§113, IF-SYS-113-V01/V02/V04, FX-01..FX-04).

A pack directory holds:

* ``pack.yaml`` - id, semver version, title, persona KPI sets, reference tables, the metrics the
  pack template lists but this release cannot express (``unsupported_metrics`` with a reason),
  eval principals and value-frequency queries for ``{value:dim#k}`` substitution;
* ``model.yaml`` - the semantic-model template written against the reference tables;
* ``golden.yaml`` - golden cases extracted from Part XVII (``scripts/extract_golden.py``);
* ``generate.py`` - the seeded fixture generator returning a :class:`Dataset`;
* ``reference.py`` - a pure-Python reference that computes golden metric expectations from
  the generated rows (an oracle independent of the SQL compiler).

Templates are drafts (IF-SYS-113-V03): a metric becomes certified only by passing its golden
tests and an explicit ``certify`` call.
"""

from __future__ import annotations

import hashlib
import importlib
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

PACK_ROOT = Path(__file__).parent
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


@dataclass(frozen=True, slots=True)
class Table:
    columns: tuple[str, ...]
    rows: list[tuple[Any, ...]]

    def records(self) -> list[dict[str, Any]]:
        return [dict(zip(self.columns, r, strict=True)) for r in self.rows]


@dataclass(slots=True)
class Dataset:
    pack: str
    seed: int
    size: str
    ddl: str
    tables: dict[str, Table]
    ground_truth: dict[str, Any]
    now: datetime
    _records: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def records(self, table: str) -> list[dict[str, Any]]:
        if table not in self._records:
            self._records[table] = self.tables[table].records()
        return self._records[table]

    @property
    def row_counts(self) -> dict[str, int]:
        return {name: len(t.rows) for name, t in self.tables.items()}

    def fingerprint(self) -> str:
        """SHA-256 over every table's rows in a canonical text form (FX-01 determinism)."""
        h = hashlib.sha256()
        for name in sorted(self.tables):
            t = self.tables[name]
            h.update(f"{name}:{','.join(t.columns)}\n".encode())
            for row in t.rows:
                h.update(("|".join(_canon(v) for v in row) + "\n").encode())
        return h.hexdigest()

    def write_sqlite(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        con = sqlite3.connect(path)
        try:
            con.executescript(self.ddl)
            for name, t in self.tables.items():
                marks = ",".join("?" * len(t.columns))
                # Table and column names come from the pack's own DDL, never from input.
                sql = f"INSERT INTO {name} ({','.join(t.columns)}) VALUES ({marks})"  # noqa: S608
                con.executemany(sql, [tuple(_sqlite(v) for v in r) for r in t.rows])
            con.commit()
        finally:
            con.close()
        return path

    def write_duckdb(self, path: Path) -> Path:
        import duckdb

        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        con = duckdb.connect(str(path))
        try:
            for stmt in (s.strip() for s in self.ddl.split(";")):
                if stmt:
                    con.execute(stmt)
            for name, t in self.tables.items():
                if t.rows:
                    marks = ",".join("?" * len(t.columns))
                    # Table and column names come from the pack's own DDL, never from input.
                    sql = f"INSERT INTO {name} ({','.join(t.columns)}) VALUES ({marks})"  # noqa: S608
                    con.executemany(sql, t.rows)
        finally:
            con.close()
        return path


def _canon(v: Any) -> str:
    if v is None:
        return "\\N"
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, Decimal):
        return format(v, "f")
    return str(v)


def _sqlite(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    if isinstance(v, date):
        return v.isoformat()
    return v


@dataclass(frozen=True, slots=True)
class Pack:
    id: str
    path: Path
    meta: dict[str, Any]
    model_text: str
    cases: list[dict[str, Any]]

    @property
    def version(self) -> str:
        return str(self.meta["version"])

    @property
    def declarative(self) -> bool:
        """Declarative packs (ADR-045) are YAML only: ``fixture.yaml`` drives the generic
        generator, reference and documents; RST/RTL keep hand-written Python modules."""
        return (self.path / "fixture.yaml").is_file()

    def fixture_spec(self) -> dict[str, Any]:
        spec: dict[str, Any] = yaml.safe_load(
            (self.path / "fixture.yaml").read_text(encoding="utf-8")
        )["fixture"]
        return spec

    def generate(self, seed: int = 42, size: str = "tiny") -> Dataset:
        if self.declarative:
            from insightflow.packs.declarative.generator import generate

            return generate(self.id, self.fixture_spec(), seed=seed, size=size)
        mod = importlib.import_module(f"insightflow.packs.{self.id}.generate")
        ds: Dataset = mod.generate(seed=seed, size=size)
        return ds

    def documents(self, ds: Dataset) -> list[Any]:
        """Fixture documents (FX-03) derived from ``ds``: policies, SOPs, targets."""
        if self.declarative:
            from insightflow.packs.declarative import documents as ddocs

            return ddocs.build(self, ds)
        try:
            mod = importlib.import_module(f"insightflow.packs.{self.id}.documents")
        except ModuleNotFoundError:
            return []
        docs: list[Any] = mod.build(ds)
        return docs

    def golden_tests(self, ds: Dataset) -> list[dict[str, Any]]:
        if self.declarative:
            from insightflow.packs.declarative.reference import golden_tests

            return golden_tests(self, ds)
        mod = importlib.import_module(f"insightflow.packs.{self.id}.reference")
        tests: list[dict[str, Any]] = mod.golden_tests(ds)
        return tests

    def reference(self, ds: Dataset) -> Any:
        """Object with ``ATOMICS``, ``FORMULAS`` and ``sources(ds)`` (refcalc contract)."""
        if self.declarative:
            from insightflow.packs.declarative.reference import reference_for

            return reference_for(self, ds)
        return importlib.import_module(f"insightflow.packs.{self.id}.reference")

    def doc_questions(self) -> list[dict[str, Any]]:
        path = self.path / "doc_questions.yaml"
        if path.is_file():
            qs: list[dict[str, Any]] = yaml.safe_load(path.read_text(encoding="utf-8"))["questions"]
            return qs
        if self.declarative:
            from insightflow.packs.declarative.documents import doc_questions

            return doc_questions(self)
        return []

    def model_with_golden_tests(self, ds: Dataset) -> str:
        """The model template plus golden metric tests whose expectations come from the
        pure-Python reference over ``ds`` (FX + IF-SYS-113-V02)."""
        doc = yaml.safe_load(self.model_text)
        tests = self.golden_tests(ds)
        doc["golden_tests"] = tests
        for m in doc["metrics"]:
            m["golden_tests"] = [t["id"] for t in tests if t["metric"] == m["id"]]
        return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


def available() -> list[str]:
    return sorted(p.parent.name for p in PACK_ROOT.glob("*/pack.yaml"))


def load_pack(pack_id: str) -> Pack:
    path = PACK_ROOT / pack_id
    if not (path / "pack.yaml").is_file():
        raise ValueError(f"unknown pack {pack_id!r}; available: {available()}")
    meta = yaml.safe_load((path / "pack.yaml").read_text(encoding="utf-8"))["pack"]
    model_text = (path / "model.yaml").read_text(encoding="utf-8")
    golden = path / "golden.yaml"
    cases = yaml.safe_load(golden.read_text(encoding="utf-8"))["cases"] if golden.is_file() else []
    return Pack(pack_id, path, meta, model_text, cases)


@dataclass(frozen=True, slots=True)
class LintIssue:
    severity: str  # error | warning
    code: str
    message: str


def lint_pack(pack: Pack, ds: Dataset | None = None, catalog: Any = None) -> list[LintIssue]:
    """Pack lint (IF-SYS-113-V04): metadata, model (against the fixture catalog when given),
    KPI sets, golden metric tests, golden cases and fixture tables."""
    from insightflow.errors import SemanticModelError
    from insightflow.semantic import load_model_text

    issues: list[LintIssue] = []

    def err(code: str, msg: str) -> None:
        issues.append(LintIssue("error", code, msg))

    meta = pack.meta
    for key in ("id", "version", "title", "persona_kpis", "reference_tables", "principals"):
        if key not in meta:
            err("PACK-META", f"pack.yaml lacks {key!r}")
    if meta.get("id") != pack.id:
        err("PACK-META", f"pack.yaml id {meta.get('id')!r} does not match directory {pack.id!r}")
    if not SEMVER.match(str(meta.get("version", ""))):
        err("PACK-SEMVER", f"version {meta.get('version')!r} is not semver MAJOR.MINOR.PATCH")
    try:
        text = pack.model_with_golden_tests(ds) if ds is not None else pack.model_text
        model = load_model_text(text, catalog)
    except SemanticModelError as exc:  # the lint reports, it never raises
        err("PACK-MODEL", f"model.yaml does not lint clean: {exc}")
        for line in getattr(exc, "issues", ())[:20]:
            err("PACK-MODEL", str(line))
        return issues
    for w in model.warnings:
        issues.append(LintIssue("warning", "PACK-MODEL", str(w)))
    metric_ids = {m.id for m in model.model.metrics}
    unsupported = set(meta.get("unsupported_metrics", {}))
    template = set(meta.get("template_metrics", []))
    missing = template - metric_ids - unsupported
    if missing:
        err(
            "PACK-COVERAGE",
            f"template metrics neither modelled nor declared unsupported: {sorted(missing)}",
        )
    for persona, kpis in meta.get("persona_kpis", {}).items():
        for k in kpis:
            if k not in metric_ids and k not in unsupported:
                err("PACK-KPI", f"persona {persona} KPI {k!r} is not a metric of the pack")
    if ds is not None:
        for tid in sorted(set(ds.tables) ^ set(meta.get("reference_tables", []))):
            err("PACK-TABLES", f"fixture/reference table mismatch: {tid}")
        per_metric: dict[str, set[str]] = {}
        for t in model.model.golden_tests:
            per_metric.setdefault(t.metric, set()).add(t.kind)
        for m in model.model.metrics:
            kinds = per_metric.get(m.id, set())
            if kinds != {"scalar", "breakdown", "edge"}:
                err(
                    "PACK-GOLDEN",
                    f"metric {m.id} needs scalar, breakdown and edge golden tests; "
                    f"has {sorted(kinds)}",
                )
    ids = [c["id"] for c in pack.cases]
    if len(ids) != len(set(ids)):
        err("PACK-CASES", "duplicate golden case ids")
    known = metric_ids | unsupported
    for c in pack.cases:
        for mid in c.get("expected", {}).get("metrics", []):
            if mid not in known:
                err("PACK-CASES", f"{c['id']} references unknown metric {mid!r}")
    cards_path = pack.path / "cards.yaml"
    if cards_path.is_file():  # Part XVI cards: the model must speak the cards' vocabulary
        cards = yaml.safe_load(cards_path.read_text(encoding="utf-8"))

        def norm(x: str) -> str:
            return " ".join(x.lower().replace("-", " ").split())

        for mid, card in cards["metrics"].items():
            if mid not in pack.meta["template_metrics"]:
                err("PACK-CARDS", f"card metric {mid!r} is not a template metric")
            cm = model.model.metric(mid)
            if cm is None:
                continue
            names = {norm(cm.label), *(norm(x) for x in cm.synonyms)}
            if norm(card["label"]) not in names:
                err("PACK-CARDS", f"metric {mid}: card label {card['label']!r} missing")
            for syn in card["synonyms"]:
                if norm(syn) not in names:
                    err("PACK-CARDS", f"metric {mid}: card synonym {syn!r} missing")
        for did, card in cards["dimensions"].items():
            cd = model.model.dimension(did)
            if cd is None:
                err("PACK-CARDS", f"card dimension {did!r} is not in the model")
                continue
            names = {norm(cd.label or cd.id), *(norm(x) for x in cd.synonyms)}
            for syn in [card["label"], *card["synonyms"]]:
                if norm(syn) not in names and "/" not in syn:
                    err("PACK-CARDS", f"dimension {did}: card synonym {syn!r} missing")
    return issues
