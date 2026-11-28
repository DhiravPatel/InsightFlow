"""``insightflow bugreport`` (ZC-OPS-08): a redacted diagnostics bundle the user reviews and
attaches to an issue themselves. Nothing is uploaded.

Included: versions (InsightFlow, Python, platform, installed dependency versions); the
config with every secret removed (DSNs become their reference: ``env:VAR``,
``secretfile:PATH``, or the URL with its password masked); the zero-cost attestation
summary; the store's integrity check, applied migrations, and per-table row *counts*; whether
the audit chain verifies; and answer-cache size and health.

Never included: customer rows, questions, answers, SQL text, tenant or user ids, audit or
feedback payloads, environment variable values, or the home directory path (shown as ``~``).
``README.txt`` in the bundle states this so the user can check before sharing.
"""

from __future__ import annotations

import json
import platform
import sqlite3
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from insightflow.config.loader import LoadedConfig
from insightflow.obs.logging import redact_value

README = """InsightFlow bug report bundle
=============================

Created by `insightflow bugreport`. Review the files before you share them.

Included: versions, the redacted config (no passwords, tokens, or DSN secrets), the zero-cost
attestation summary, metadata-store health (integrity check, migrations, row counts per
table), audit-chain verification, and answer-cache size.

Not included: your data, questions, answers, SQL, tenant or user ids, audit or feedback
contents, environment variable values, or your home directory path.
"""


def _home(text: str) -> str:
    home = str(Path.home())
    return text.replace(home, "~") if home and home != "/" else text


def _scrub(value: Any, key: str = "") -> Any:
    value = redact_value(key, value)
    if isinstance(value, str):
        return _home(value)
    if isinstance(value, dict):
        return {k: _scrub(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, key) for v in value]
    return value


def redacted_config(loaded: LoadedConfig) -> dict[str, Any]:
    from insightflow.catalog.connectors.base import dsn_reference

    doc = loaded.config.model_dump(mode="json")
    for c in doc.get("connectors", []):
        c["dsn_ref"] = _home(dsn_reference(str(c.pop("dsn", ""))))
    out: dict[str, Any] = _scrub(doc)
    for c, ref in zip(
        out.get("connectors", []), [c["dsn_ref"] for c in doc.get("connectors", [])], strict=True
    ):
        c["dsn_ref"] = ref  # already a reference; keep it legible
    return out


def store_health(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"exists": False}
    info: dict[str, Any] = {"exists": True, "bytes": path.stat().st_size}
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        return {**info, "open_error": type(exc).__name__}
    try:
        info["integrity_check"] = str(con.execute("PRAGMA integrity_check").fetchone()[0])
        info["migrations"] = [
            int(r[0]) for r in con.execute("SELECT version FROM schema_migrations ORDER BY version")
        ]
        tables = [
            str(r[0])
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            )
        ]
        info["row_counts"] = {
            t: int(con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0])  # noqa: S608
            for t in tables
            if t.replace("_", "").isalnum()
        }
    except sqlite3.DatabaseError as exc:
        info["error"] = type(exc).__name__
    finally:
        con.close()
    return info


def _versions() -> dict[str, str | None]:
    from importlib import metadata as im

    names = (
        "insightflow", "sqlglot", "duckdb", "pydantic", "jsonschema", "PyYAML", "pg8000",
        "PyMySQL", "starlette", "fastapi", "uvicorn", "cryptography", "pypdf", "pdfplumber",
        "onnxruntime", "sqlite-vec", "llama-cpp-python", "statsmodels",
    )  # fmt: skip
    out: dict[str, str | None] = {}
    for n in names:
        try:
            out[n] = im.version(n)
        except im.PackageNotFoundError:
            out[n] = None
    return out


def build(loaded: LoadedConfig, out: Path) -> Path:
    from insightflow.config.attestation import build_attestation

    out = Path(out)
    if out.exists():
        raise FileExistsError(f"{out} already exists")
    store_path = loaded.resolve_path(loaded.config.metadata.path)
    att = build_attestation(loaded)
    report: dict[str, Any] = {
        "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "python": sys.version.split()[0],
        "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
        "sqlite": sqlite3.sqlite_version,
        "versions": _versions(),
        "profile": loaded.config.profile,
        "zero_cost": {"ok": att.zero_cost_ok, "problems": list(att.problems)},
        "store": store_health(store_path),
        "audit_chain_ok": None,
        "answer_cache": None,
    }
    if report["store"].get("integrity_check") == "ok":
        from insightflow.audit.log import AuditLog
        from insightflow.catalog.store import MetadataStore

        try:
            store = MetadataStore(store_path).open(migrate=False)
        except Exception as exc:
            report["store"]["open_error"] = getattr(exc, "code", type(exc).__name__)
        else:
            try:
                ok, bad = AuditLog(store).verify()
                report["audit_chain_ok"] = ok if ok else f"broken at event {bad}"
            finally:
                store.close()
    cache = loaded.config.cache
    if cache.engine == "duckdb":
        cpath = loaded.resolve_path(cache.path)
        report["answer_cache"] = {
            "enabled": cache.max_mb > 0,
            "bytes": cpath.stat().st_size if cpath.exists() else 0,
            "set_aside_files": len(list(cpath.parent.glob(cpath.name + ".corrupt-*"))),
        }
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("README.txt", README)
        z.writestr("report.json", json.dumps(report, indent=2, sort_keys=True) + "\n")
        z.writestr("config.redacted.yaml", yaml.safe_dump(redacted_config(loaded), sort_keys=False))
    out.chmod(0o600)
    return out
