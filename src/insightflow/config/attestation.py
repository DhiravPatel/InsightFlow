"""Zero-cost attestation for ``insightflow doctor --zero-cost`` (ZC-CFG-02, IF-SYS-115-V04).

The attestation lists every component the given configuration enables, its licence, whether
it makes network calls, and a SHA-256 attestation hash over a canonical JSON body. The hash
is deterministic for a given (insightflow version, config fingerprint, component set and
licences) so it can be recorded in release evidence and re-verified.

Licences are verified from installed package metadata where the component is a Python
distribution; otherwise the registry's declared licence is reported with
``licence_source = "declared"`` so a reader can tell the two apart.
"""

from __future__ import annotations

import hashlib
import importlib.metadata as im
import json
import sqlite3
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Literal

from insightflow import __version__
from insightflow.config.licences import Verdict, classify_expression, licence_from_metadata
from insightflow.config.loader import LoadedConfig

Network = Literal["none", "loopback", "outbound"]

ATTESTATION_SCHEMA = "insightflow.zero_cost_attestation/1"


@dataclass(frozen=True, slots=True)
class ComponentSpec:
    id: str
    name: str
    role: str
    declared_licence: str
    network: Network
    distribution: str | None = None  # Python distribution to verify the licence against


@dataclass(frozen=True, slots=True)
class AttestedComponent:
    id: str
    name: str
    role: str
    licence: str
    licence_source: str  # "metadata" | "declared"
    licence_verdict: str
    network: Network
    installed: bool | None  # None when not a Python distribution
    version: str | None


_PY = ComponentSpec("python", "CPython", "core runtime", "PSF-2.0", "none")
_SQLITE = ComponentSpec("sqlite", "SQLite (stdlib sqlite3)", "metadata store", "blessing", "none")
_FTS5 = ComponentSpec("sqlite_fts5", "SQLite FTS5", "lexical retrieval", "blessing", "none")
_CORE_DISTS: tuple[ComponentSpec, ...] = (
    ComponentSpec("sqlglot", "sqlglot", "SQL AST / dialects", "MIT", "none", "sqlglot"),
    ComponentSpec("pydantic", "pydantic", "contracts", "MIT", "none", "pydantic"),
    ComponentSpec(
        "jsonschema", "jsonschema", "closed-schema validation", "MIT", "none", "jsonschema"
    ),
    ComponentSpec("pyyaml", "PyYAML", "config / semantic model", "MIT", "none", "PyYAML"),
    ComponentSpec(
        "duckdb", "DuckDB", "core dependency (cache, file sources)", "MIT", "none", "duckdb"
    ),
)

_OPTIONAL: dict[str, ComponentSpec] = {
    "vector:sqlite_vec": ComponentSpec(
        "sqlite_vec", "sqlite-vec", "vector retrieval", "MIT OR Apache-2.0", "none", "sqlite-vec"
    ),
    "vector:duckdb_vss": ComponentSpec(
        "duckdb_vss",
        "DuckDB vss extension (must be pre-installed; autoinstall is disabled)",
        "vector retrieval",
        "MIT",
        "none",
    ),
    "vector:hnswlib": ComponentSpec(
        "hnswlib", "hnswlib", "vector retrieval", "Apache-2.0", "none", "hnswlib"
    ),
    "vector:lancedb": ComponentSpec(
        "lancedb", "LanceDB (embedded)", "vector retrieval", "Apache-2.0", "none", "lancedb"
    ),
    "embed:onnx": ComponentSpec(
        "onnxruntime", "ONNX Runtime", "local embeddings", "MIT", "none", "onnxruntime"
    ),
    "embed:sentence_transformers": ComponentSpec(
        "sentence_transformers",
        "sentence-transformers",
        "local embeddings",
        "Apache-2.0",
        "none",
        "sentence-transformers",
    ),
    "model:llamacpp": ComponentSpec(
        "llama_cpp", "llama-cpp-python", "local LLM runtime", "MIT", "none", "llama-cpp-python"
    ),
    "model:ollama": ComponentSpec(
        "ollama",
        "Ollama (separate local process, reached over loopback HTTP)",
        "local LLM runtime",
        "MIT",
        "loopback",
    ),
    "server": ComponentSpec(
        "starlette_uvicorn",
        "Starlette + Uvicorn",
        "sidecar / studio HTTP surface",
        "BSD-3-Clause",
        "loopback",
        "starlette",
    ),
    "metrics_endpoint": ComponentSpec(
        "metrics_endpoint",
        "Prometheus-text /metrics endpoint",
        "observability",
        "Apache-2.0",
        "loopback",
    ),
}


def _enabled_specs(loaded: LoadedConfig) -> list[ComponentSpec]:
    cfg = loaded.config
    specs: list[ComponentSpec] = [_PY, _SQLITE, *_CORE_DISTS]
    if cfg.retrieval.enabled:
        specs.append(_FTS5)
        if cfg.retrieval.vector.engine != "none":
            specs.append(_OPTIONAL[f"vector:{cfg.retrieval.vector.engine}"])
        if cfg.retrieval.embeddings.provider != "none":
            key = f"embed:{cfg.retrieval.embeddings.provider}"
            if key in _OPTIONAL:
                specs.append(_OPTIONAL[key])
    providers = {cfg.models.default_provider} | {
        t.provider for t in cfg.models.tiers.values() if t.enabled
    }
    for p in sorted(providers - {"none"}):
        key = f"model:{p}"
        specs.append(
            _OPTIONAL.get(
                key,
                ComponentSpec(
                    f"remote_model_{p}",
                    f"Remote model provider '{p}'",
                    "Tier X model (Outside Zero-Cost profile)",
                    "LicenseRef-Proprietary",
                    "outbound",
                ),
            )
        )
    if cfg.mode in ("sidecar", "studio"):
        specs.append(_OPTIONAL["server"])
    if cfg.observability.metrics_endpoint:
        specs.append(_OPTIONAL["metrics_endpoint"])
    unique = {s.id: s for s in specs}
    return sorted(unique.values(), key=lambda s: s.id)


DistLookup = Callable[[str], im.Distribution | None]


def _lookup(name: str) -> im.Distribution | None:
    try:
        return im.distribution(name)
    except im.PackageNotFoundError:
        return None


def _attest(spec: ComponentSpec, lookup: DistLookup) -> AttestedComponent:
    licence, source, installed, version = spec.declared_licence, "declared", None, None
    if spec.id == "python":
        version = ".".join(map(str, sys.version_info[:3]))
    elif spec.id in ("sqlite", "sqlite_fts5"):
        version = sqlite3.sqlite_version
    if spec.distribution is not None:
        dist = lookup(spec.distribution)
        installed = dist is not None
        if dist is not None:
            version = dist.version
            meta = licence_from_metadata(dist)
            if meta.expression:
                licence, source = meta.expression, "metadata"
    verdict = classify_expression(licence)
    return AttestedComponent(
        spec.id,
        spec.name,
        spec.role,
        licence,
        source,
        verdict.value,
        spec.network,
        installed,
        version,
    )


@dataclass(frozen=True, slots=True)
class Attestation:
    schema: str
    insightflow_version: str
    profile: str
    config_fingerprint: str
    components: tuple[AttestedComponent, ...]
    outside_zero_cost: tuple[str, ...]
    zero_cost_ok: bool
    problems: tuple[str, ...]
    attestation_hash: str
    #: IF-SYS-008: host plugin modules. Their code is the adopter's own: InsightFlow enforces
    #: read-only tools and governed data access at run time but cannot attest what the module
    #: itself imports or calls, so they are listed for review.
    plugins: tuple[str, ...] = ()

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True)


def sqlite_fts5_status() -> tuple[bool, bool]:
    """(FTS5 available, trigram tokenizer available) in the linked SQLite library."""
    con = sqlite3.connect(":memory:")
    try:
        try:
            con.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        except sqlite3.OperationalError:
            return False, False
        try:
            con.execute("CREATE VIRTUAL TABLE t3 USING fts5(x, tokenize='trigram')")
        except sqlite3.OperationalError:
            return True, False
        return True, True
    finally:
        con.close()


def build_attestation(loaded: LoadedConfig, lookup: DistLookup = _lookup) -> Attestation:
    components = tuple(_attest(s, lookup) for s in _enabled_specs(loaded))
    problems: list[str] = []
    if any(c.id == "sqlite_fts5" for c in components):
        fts5, trigram = sqlite_fts5_status()
        if not fts5:
            problems.append("sqlite_fts5: linked SQLite library lacks FTS5")
        elif not trigram:
            problems.append("sqlite_fts5: linked SQLite lacks the trigram tokenizer (VI-02)")
    for c in components:
        if c.licence_verdict != Verdict.ALLOWED.value:
            problems.append(f"{c.id}: licence {c.licence!r} is {c.licence_verdict}")
        if c.network == "outbound":
            problems.append(f"{c.id}: makes outbound network calls")
        if c.installed is False:
            problems.append(f"{c.id}: enabled by config but not installed")
    notices = tuple(f.describe() for f in loaded.outside_zero_cost)
    if loaded.config.profile != "zero_cost":
        problems.append(f"profile is {loaded.config.profile!r}, not 'zero_cost'")
    body = {
        "schema": ATTESTATION_SCHEMA,
        "insightflow_version": __version__,
        "profile": loaded.config.profile,
        "config_fingerprint": loaded.fingerprint,
        "components": [asdict(c) for c in components],
        "outside_zero_cost": list(notices),
    }
    plugins = tuple(loaded.config.plugins.modules)
    if plugins:  # only then, so attestations without plugins keep their hash
        body["plugins"] = list(plugins)
    digest = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return Attestation(
        ATTESTATION_SCHEMA,
        __version__,
        loaded.config.profile,
        loaded.fingerprint,
        components,
        notices,
        not problems,
        tuple(problems),
        digest,
        plugins,
    )


def render_text(att: Attestation) -> str:
    lines = [
        "InsightFlow zero-cost attestation",
        f"  insightflow {att.insightflow_version}   profile: {att.profile}",
        f"  config fingerprint: {att.config_fingerprint}",
        "",
        f"  {'component':22} {'version':12} {'network':9} {'licence (source)':38} verdict",
    ]
    for c in att.components:
        lic = f"{c.licence} ({c.licence_source})"
        lines.append(
            f"  {c.id:22} {c.version or '-':12} {c.network:9} {lic:38} {c.licence_verdict}"
        )
    if att.outside_zero_cost:
        lines += ["", "  Outside Zero-Cost profile:"] + [
            f"    - {n}" for n in att.outside_zero_cost
        ]
    if att.plugins:
        lines += [
            "",
            "  Plugin modules (host code; review it: InsightFlow enforces read-only tools",
            "  and governed data access, but does not inspect the module):",
        ]
        lines += [f"    - {m}" for m in att.plugins]
    lines += [""] + [f"  PROBLEM: {p}" for p in att.problems]
    lines += [
        f"  paid calls required: {'none' if att.zero_cost_ok else 'see problems'}",
        f"  zero-cost: {'PASS' if att.zero_cost_ok else 'FAIL'}",
        f"  attestation hash: sha256:{att.attestation_hash}",
    ]
    return "\n".join(lines)
