"""Eval environment for one pack: fixture databases, config, policy, client, certification.

Everything is local files under a work directory (EV-04): the seeded fixture is written to
SQLite and DuckDB, the pack model gets golden metric tests computed by the pack's pure-Python
reference, and metrics are certified only when those tests pass on the real connector
(IF-SYS-113-V03). Nothing is assumed certified.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from insightflow.api.client import InsightFlow
from insightflow.context.user_context import UserContext
from insightflow.packs.framework import Dataset, Pack
from insightflow.verify.metric_tests import GoldenOutcome

TENANT = "eval"


@dataclass
class PackEnv:
    pack: Pack
    dataset: Dataset
    workdir: Path
    client: InsightFlow
    now: datetime
    golden: list[GoldenOutcome] = field(default_factory=list)
    certified: list[str] = field(default_factory=list)
    certification_blocked: dict[str, str] = field(default_factory=dict)
    sqlite_path: Path | None = None
    documents: Any = None
    doc_truth: dict[str, Any] = field(default_factory=dict)

    def principal(self, persona: str) -> UserContext:
        p = self.pack.meta["principals"][persona]
        return UserContext(
            tenant_id=TENANT,
            user_id=p["user"],
            roles=tuple(p["roles"]),
            timezone=self.pack.meta.get("timezone", "UTC"),
            locale=self.pack.meta.get("locale", "en-IN"),
        )

    def certifier(self) -> UserContext:
        c = self.pack.meta["certifier"]
        return UserContext(
            tenant_id=TENANT,
            user_id=c["user"],
            roles=tuple(c["roles"]),
            timezone=self.pack.meta.get("timezone", "UTC"),
        )

    def visible_keys(self, persona: str) -> list[int]:
        p = self.pack.meta["principals"][persona]
        keys: list[int] = (
            p.get("outlets") or p.get("stores") or p.get("keys") or self.pack.meta["all_keys"]
        )
        return keys

    def substitute_value(self, dim: str, k: int, persona: str) -> str | None:
        """``{value:dim#k}``: the k-th most frequent value visible to the persona (XVII)."""
        if "value_frequency" not in self.pack.meta:  # declarative packs: from the fixture
            return self._frequent_value(dim, k, persona)
        sql = self.pack.meta["value_frequency"].get(dim)
        if sql is None or self.sqlite_path is None:
            return None
        ids = ",".join(str(int(x)) for x in self.visible_keys(persona))
        con = sqlite3.connect(self.sqlite_path)
        try:
            rows = con.execute(sql.replace("{outlets}", ids).replace("{stores}", ids)).fetchall()
        finally:
            con.close()
        return str(rows[k - 1][0]) if len(rows) >= k else None

    def _frequent_value(self, dim: str, k: int, persona: str) -> str | None:
        """k-th most frequent value of ``dim`` among the fact rows the persona can see
        (rows of the pack's ``frequency_source`` entity, scoped by ``scope_key``)."""
        from collections import Counter

        ref = self.pack.reference(self.dataset)
        ent = (self.pack.meta.get("frequency_source") or {}).get(dim) or self.pack.meta[
            "frequency_source"
        ]["default"]
        rows: list[dict[str, Any]] = next(
            (rs for n, rs in ref.sources(self.dataset).items() if n.split("@")[0] == ent), []
        )
        p = self.pack.meta["principals"][persona]
        keys, sk = p.get("keys"), self.pack.meta.get("scope_key")
        counts = Counter(
            r.get(dim)
            for r in rows
            if r.get(dim) is not None and (not keys or not sk or r.get(sk) in keys)
        )
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0])))
        return str(ranked[k - 1][0]) if len(ranked) >= k else None

    def close(self) -> None:
        self.client.close()


def build(pack: Pack, workdir: Path, *, seed: int = 42, size: str = "tiny") -> PackEnv:
    workdir.mkdir(parents=True, exist_ok=True)
    ds = pack.generate(seed=seed, size=size)
    sqlite_path = ds.write_sqlite(workdir / f"{pack.id}.sqlite")
    ds.write_duckdb(workdir / f"{pack.id}.duckdb")
    (workdir / "model.yaml").write_text(pack.model_with_golden_tests(ds), encoding="utf-8")
    (workdir / "policy.yaml").write_text(
        (pack.path / "policy.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    cfg: dict[str, Any] = {
        "profile": "zero_cost",
        # The harness replays hundreds of questions per principal in seconds; admission
        # control's per-minute budget would throttle it, so the eval config lifts it.
        "runtime": {"per_principal_queries_per_minute": 1_000_000},
        "metadata": {"path": str(workdir / "catalog.db")},
        "connectors": [
            {"id": "pos", "kind": "sqlite", "dsn": str(sqlite_path)},
            {"id": "pos_duck", "kind": "duckdb", "dsn": str(workdir / f"{pack.id}.duckdb")},
        ],
        "semantic": {"paths": [str(workdir / "model.yaml")]},
        "policy": {"path": str(workdir / "policy.yaml")},
        "personas": {"role_map": pack.meta["role_map"]},
        "security": {"certifier_roles": list(pack.meta["certifier"]["roles"])},
        "cache": {"engine": "duckdb", "path": str(workdir / "cache.duckdb"), "max_mb": 64},
        "retrieval": {"index_path": str(workdir / "index")},
    }
    (workdir / "insightflow.yaml").write_text(
        yaml.safe_dump({"insightflow": cfg}, sort_keys=False), encoding="utf-8"
    )
    client = InsightFlow.from_config(workdir / "insightflow.yaml").open()
    tz = ZoneInfo(pack.meta.get("timezone", "UTC"))
    env = PackEnv(pack, ds, workdir, client, ds.now.replace(tzinfo=tz), sqlite_path=sqlite_path)
    gov = env.certifier()
    client.discover(gov, "pos")  # catalog for scan estimates and table queries (IX.8.2)
    client.build_value_index(gov, "pos")
    docs = pack.documents(ds)
    if docs:  # FX-03 policy, SOP and target documents
        from insightflow.packs.docs import write_docs

        write_docs(docs, workdir / "docs")
        env.documents = client.ingest_documents(gov, workdir / "docs", today=ds.now.date())
        env.doc_truth = {
            d.doc_id: d.truth for d in docs if d.truth and not d.truth.get("superseded")
        }
    env.golden = client.run_golden_tests(gov, "pos")
    _certify(env, gov)
    return env


def _certify(env: PackEnv, gov: UserContext) -> None:
    """Certify metrics whose golden tests all passed, components before derived metrics."""
    from insightflow.errors import InsightFlowError

    model = env.client._model(gov)
    failed = {o.metric_id for o in env.golden if not o.passed}
    pending = [m.id for m in model.model.metrics]
    for _round in range(len(pending)):
        progressed = False
        for mid in list(pending):
            if mid in failed:
                env.certification_blocked[mid] = "golden test failed"
                pending.remove(mid)
                continue
            try:
                env.client.certify(gov, mid, note="eval harness: golden tests passed")
            except InsightFlowError as exc:
                env.certification_blocked[mid] = f"{exc.code}: {exc.detail}"
                continue
            env.certified.append(mid)
            env.certification_blocked.pop(mid, None)
            pending.remove(mid)
            progressed = True
        if not progressed:
            break
