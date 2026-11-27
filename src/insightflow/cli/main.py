"""``insightflow`` command line (stdlib argparse; no extra dependency).

Operator commands: ``doctor`` (--zero-cost, --licences, --sizing), ``connect``, ``discover``,
``lint``, ``migrate``, ``backup``, ``compile``, ``metric-test``, ``certify``, ``ask``,
``explain``, ``index-values``, ``load-vql``, ``audit-verify``, ``eval run``,
``pack lint|generate``, ``documents ingest|list``, ``calibration install``. Commands from
the CLAUDE.md layout that do not work yet (init, suggest, studio, mcp) are not registered.

The CLI is a trusted operator surface: it acts as ``--user`` (default: the OS user) within
``--tenant`` and builds a ``UserContext`` with ``auth_source="cli"``.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from insightflow import __version__
from insightflow.config import attestation, licences
from insightflow.config.loader import LoadedConfig, default_config, load_config
from insightflow.errors import InsightFlowError

if TYPE_CHECKING:
    from insightflow.api.client import InsightFlow
    from insightflow.context.user_context import UserContext

EXIT_OK = 0
EXIT_FAIL = 1
EXIT_CONFIG = 2


def _find_upwards(name: str, start: Path) -> Path | None:
    for d in (start, *start.parents):
        candidate = d / name
        if candidate.exists():
            return candidate
    return None


def _doctor(args: argparse.Namespace) -> int:
    if not (args.zero_cost or args.licences or args.sizing):
        print("doctor: choose --zero-cost, --licences and/or --sizing", file=sys.stderr)
        return EXIT_CONFIG
    status = EXIT_OK

    if args.sizing:
        from insightflow.config import sizing

        print(sizing.render(sizing.measure()))

    if args.zero_cost:
        try:
            loaded: LoadedConfig = load_config(args.config) if args.config else default_config()
        except InsightFlowError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_CONFIG
        att = attestation.build_attestation(loaded)
        text = att.to_json() if args.format == "json" else attestation.render_text(att)
        print(text)
        if args.output:
            Path(args.output).write_text(att.to_json() + "\n", encoding="utf-8")
        if not att.zero_cost_ok:
            status = EXIT_FAIL

    if args.licences:
        lock = Path(args.lock) if args.lock else _find_upwards("uv.lock", Path.cwd())
        if lock is None or not lock.exists():
            print("doctor --licences: uv.lock not found (use --lock PATH)", file=sys.stderr)
            return EXIT_CONFIG
        overrides = (
            Path(args.overrides) if args.overrides else lock.parent / "licence-overrides.toml"
        )
        report = licences.check_lock(lock, overrides)
        if args.format == "markdown":
            print(licences.render_markdown(report))
        else:
            print(licences.render_text(report))
        if not report.ok:
            status = EXIT_FAIL
    return status


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="insightflow")
    parser.add_argument("--version", action="version", version=f"insightflow {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="health and compliance checks")
    doctor.add_argument("--zero-cost", action="store_true", help="print cost attestation")
    doctor.add_argument("--sizing", action="store_true", help="benchmark host, recommend tier")
    doctor.add_argument(
        "--licences",
        "--licenses",
        action="store_true",
        help="check licences of every package in uv.lock",
    )
    doctor.add_argument("--config", help="path to insightflow.yaml (default: built-in profile)")
    doctor.add_argument("--lock", help="path to uv.lock (default: search upwards from cwd)")
    doctor.add_argument("--overrides", help="path to licence-overrides.toml")
    doctor.add_argument("--format", choices=("text", "json", "markdown"), default="text")
    doctor.add_argument("--output", help="also write the attestation JSON to this file")
    doctor.set_defaults(func=_doctor)
    _register_operator_commands(sub)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result: int = args.func(args)
    except InsightFlowError as exc:
        print(str(exc), file=sys.stderr)
        for issue in getattr(exc, "issues", ()):
            print(f"  {issue}", file=sys.stderr)
        return EXIT_FAIL
    return result


# --- operator commands ---------------------------------------------------------------


def _client(args: argparse.Namespace) -> InsightFlow:
    from insightflow.api.client import InsightFlow

    return InsightFlow.from_config(args.config).open()


def _cli_ctx(args: argparse.Namespace) -> UserContext:
    from insightflow.context.user_context import UserContext

    user = args.user or getpass.getuser()
    return UserContext(
        tenant_id=args.tenant,
        user_id=user,
        roles=tuple(args.role or ()),
        timezone=args.timezone,
        auth_source="cli",
    )


def _cmd_connect(args: argparse.Namespace) -> int:
    with _client(args) as client:
        report = client.check_source(args.source)
    print(
        f"source {report.source_id}: session read-only = {report.session_read_only}; "
        f"credential can write = {report.credential_can_write}"
    )
    for f in report.findings:
        print(
            f"  {f.severity.upper()}: {f.message}"
            + (f"\n    remediation: {f.remediation}" if f.remediation else "")
        )
    return EXIT_FAIL if (args.strict and report.has_warnings) else EXIT_OK


def _cmd_discover(args: argparse.Namespace) -> int:
    with _client(args) as client:
        res = client.discover(_cli_ctx(args), args.source)
    snap = res.snapshot
    print(
        f"source {res.source_id}: catalog version {res.version} "
        f"({'new' if res.created else 'unchanged'}), {len(snap.tables)} tables, "
        f"{len(snap.relationships)} candidate joins (unreviewed)"
        + (" [TRUNCATED by catalog limits]" if snap.truncated else "")
    )
    for t in snap.tables:
        flagged = [
            f"{c.name}({c.pii_class or 'free_text'})"
            for c in t.columns
            if c.pii_class or c.free_text
        ]
        print(
            f"  {t.qualified_name}: {len(t.columns)} columns"
            + (f"; sensitive: {', '.join(flagged)}" if flagged else "")
        )
    for r in snap.relationships:
        print(
            f"  join? {r.left_table}.{','.join(r.left_columns)} -> {r.right_table}."
            f"{','.join(r.right_columns)} [{r.cardinality}, {r.source}]"
        )
    return EXIT_OK


def _cmd_lint(args: argparse.Namespace) -> int:
    with _client(args) as client:
        ctx = _cli_ctx(args)
        model = client.load_semantic_model(ctx, path=args.semantic, source_id=args.source)
    for w in model.warnings:
        print(f"  {w}")
    print(
        f"semantic model {model.model.semantic_model.id} v{model.model.semantic_model.version}: "
        f"{len(model.metrics)} metrics, {len(model.model.dimensions)} dimensions, "
        f"0 errors, {len(model.warnings)} warnings"
    )
    return EXIT_OK


def _cmd_migrate(args: argparse.Namespace) -> int:
    from insightflow.catalog.store import MetadataStore

    loaded = load_config(args.config)
    store = MetadataStore(loaded.resolve_path(loaded.config.metadata.path)).open(migrate=False)
    try:
        if args.dry_run:
            pending = store.migrate(dry_run=True)
        else:
            pending, backup = store.migrate_with_backup()
            if backup is not None:
                print(f"backup: {backup}")
    finally:
        store.close()
    verb = "would apply" if args.dry_run else "applied"
    print(f"{verb} {len(pending)} migration(s)" + "".join(f"\n  {m.name}" for m in pending))
    return EXIT_OK


def _cmd_backup(args: argparse.Namespace) -> int:
    with _client(args) as client:
        dest = client.backup(args.dest)
    print(f"backup written to {dest}")
    return EXIT_OK


def _cmd_compile(args: argparse.Namespace) -> int:
    import json
    from datetime import datetime

    now = datetime.fromisoformat(args.now) if args.now else None
    with _client(args) as client:
        ctx = _cli_ctx(args)
        client.load_semantic_model(ctx, path=args.semantic)
        compiled = client.compile(
            ctx, Path(args.ir).read_text(encoding="utf-8"), source_id=args.source, now=now
        )
    for nid, q in compiled.items():
        print(
            json.dumps(
                {
                    "node": nid,
                    "dialect": q.dialect,
                    "sql": q.sql,
                    "params": {k: str(v) for k, v in q.params.items()},
                    "certified": q.certified,
                    "warnings": list(q.warnings),
                    "assumptions": list(q.assumptions),
                },
                indent=2,
            )
        )
    return EXIT_OK


def _cmd_metric_test(args: argparse.Namespace) -> int:
    with _client(args) as client:
        ctx = _cli_ctx(args)
        client.load_semantic_model(ctx, path=args.semantic)
        outcomes = client.run_golden_tests(ctx, args.source, args.metric or None)
    for o in outcomes:
        print(
            f"  {'PASS' if o.passed else 'FAIL'} {o.test_id} ({o.metric_id} v{o.metric_version})"
            + ("" if o.passed else f": {o.detail}")
        )
    failed = sum(not o.passed for o in outcomes)
    print(f"{len(outcomes)} golden tests, {failed} failed")
    return EXIT_FAIL if failed else EXIT_OK


def _cmd_certify(args: argparse.Namespace) -> int:
    with _client(args) as client:
        ctx = _cli_ctx(args)
        client.load_semantic_model(ctx, path=args.semantic)
        rec = client.certify(ctx, args.metric, args.note or "")
    print(f"certified {rec.metric_id} v{rec.version} by {rec.approved_by} at {rec.approved_at}")
    return EXIT_OK


def _cmd_ask(args: argparse.Namespace) -> int:
    with _client(args) as client:
        resp = client.ask(args.question, _cli_ctx(args), source_id=args.source)
    if args.json:
        print(resp.model_dump_json(indent=2))
    else:
        print(
            f"[{resp.status} | route {resp.route} | level {resp.level} "
            f"| certified {resp.certified}]"
        )
        print(resp.answer)
        for a in resp.assumptions:
            print(f"  assumption: {a}")
        for limitation in resp.limitations:
            print(f"  limitation: {limitation}")
        if resp.clarification:
            for o in resp.clarification.options:
                print(f"  option: {o['label']}")
    return EXIT_OK if resp.status in ("answered", "partial", "needs_clarification") else EXIT_FAIL


def _cmd_explain(args: argparse.Namespace) -> int:
    import json

    with _client(args) as client:
        print(json.dumps(client.explain(args.question, _cli_ctx(args)), indent=2, default=str))
    return EXIT_OK


def _cmd_index_values(args: argparse.Namespace) -> int:
    with _client(args) as client:
        built = client.build_value_index(_cli_ctx(args), args.source, args.dimension or None)
    for dim, (n, truncated) in sorted(built.items()):
        print(
            f"  {dim}: {n} values" + (" (TRUNCATED at max_values_per_column)" if truncated else "")
        )
    return EXIT_OK


def _cmd_load_vql(args: argparse.Namespace) -> int:
    with _client(args) as client:
        ids = client.load_verified_queries(_cli_ctx(args), args.file)
    print(f"loaded {len(ids)} verified queries: {', '.join(ids)}")
    return EXIT_OK


def _cmd_eval_run(args: argparse.Namespace) -> int:
    import json
    from datetime import UTC, datetime

    from insightflow.eval import report
    from insightflow.eval.runner import run
    from insightflow.packs import available

    packs = args.pack or available()
    prefixes = tuple(args.case or ())
    runs, summary, calibration = run(
        packs,
        seed=args.seed,
        size=args.size,
        workdir=Path(args.workdir) if args.workdir else None,
        case_filter=(lambda c: c.id.startswith(prefixes)) if prefixes else None,
    )
    meta = {
        "packs": packs,
        "seed": args.seed,
        "size": args.size,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "version": __version__,
    }
    doc = report.to_json(runs, summary, calibration, meta)
    paths = report.write(Path(args.out), doc, calibration)
    print(report.to_markdown(doc))
    for kind, path in paths.items():
        print(f"{kind}: {path}")
    if args.baseline:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        waived = set()
        if args.waivers:
            waived = {
                line.strip()
                for line in Path(args.waivers).read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")
            }
        current = report.outcomes(runs)
        if prefixes:  # a filtered run is compared only on the cases it ran
            baseline = {k: v for k, v in baseline.items() if k.split("|")[0].startswith(prefixes)}
        blocked = report.regressions(current, baseline, waived)
        if blocked:
            print(f"EV-05: {len(blocked)} case(s) passed in the baseline and fail now:")
            for k in blocked:
                print(f"  {k}")
            return EXIT_FAIL
        print(f"EV-05: no regressions against {args.baseline}")
    return EXIT_OK


def _cmd_pack_lint(args: argparse.Namespace) -> int:
    import tempfile

    from insightflow.catalog.connectors.base import IntrospectScope
    from insightflow.catalog.connectors.sqlite import SQLiteConnector
    from insightflow.catalog.discovery import discover
    from insightflow.context.runtime import OperationScope
    from insightflow.packs import lint_pack, load_pack

    pack = load_pack(args.pack)
    ds = pack.generate(seed=args.seed, size="tiny")
    with tempfile.TemporaryDirectory() as tmp:
        db = ds.write_sqlite(Path(tmp) / f"{pack.id}.sqlite")
        conn = SQLiteConnector("lint", db)
        try:
            snap = discover(conn, IntrospectScope(), OperationScope())
        finally:
            conn.close()
        issues = lint_pack(pack, ds, snap)
    for i in issues:
        print(f"{i.severity.upper()} [{i.code}] {i.message}")
    errors = sum(1 for i in issues if i.severity == "error")
    print(f"pack {pack.id} {pack.version}: {len(pack.cases)} golden cases, {errors} error(s)")
    return EXIT_FAIL if errors else EXIT_OK


def _cmd_pack_generate(args: argparse.Namespace) -> int:
    import json

    from insightflow.packs import load_pack

    pack = load_pack(args.pack)
    ds = pack.generate(seed=args.seed, size=args.size)
    out = Path(args.out)
    ds.write_sqlite(out / f"{pack.id}.sqlite")
    ds.write_duckdb(out / f"{pack.id}.duckdb")
    manifest = {
        "pack": pack.id,
        "version": pack.version,
        "seed": args.seed,
        "size": args.size,
        "fingerprint": ds.fingerprint(),
        "row_counts": ds.row_counts,
        "now": ds.now.isoformat(),
        "ground_truth": ds.ground_truth,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print(json.dumps(manifest, indent=1))
    return EXIT_OK


def _cmd_documents_ingest(args: argparse.Namespace) -> int:
    with _client(args) as client:
        extra = {"collection": args.collection} if args.collection else {}
        rep = client.ingest_documents(
            _cli_ctx(args), args.path, remove_missing=args.remove_missing, **extra
        )
    for r in rep.results:
        print(f"  {r.status:<9} {r.doc_id} v{r.version} ({r.chunks} chunks)")
    for d in rep.removed:
        print(f"  removed   {d}")
    for e in rep.errors:
        print(f"  error     {e}")
    print(
        f"{rep.count('added')} added, {rep.count('updated')} updated, "
        f"{rep.count('unchanged')} unchanged, {len(rep.removed)} removed, {len(rep.errors)} errors"
    )
    return EXIT_FAIL if rep.errors else EXIT_OK


def _cmd_documents_list(args: argparse.Namespace) -> int:
    with _client(args) as client:
        rows = client.documents(_cli_ctx(args))
    for d in rows:
        print(f"  {d['doc_id']} v{d['version']} [{d['status']}] {d['collection']} "
              f"'{d['title']}' effective {d['effective_from']} ({d['chunks']} chunks)")  # fmt: skip
    print(f"{len(rows)} document versions")
    return EXIT_OK


def _cmd_calibration_install(args: argparse.Namespace) -> int:
    from insightflow.confidence.calibration import Calibration

    cal = Calibration.from_json(Path(args.file).read_text(encoding="utf-8"))
    with _client(args) as client:
        version = client.install_calibration(_cli_ctx(args), cal, source=args.source_note)
    print(f"installed calibration {version} (support {cal.support}, ECE {cal.ece_by_route})")
    return EXIT_OK


def _cmd_audit_verify(args: argparse.Namespace) -> int:
    with _client(args) as client:
        ok, bad = client.verify_audit_chain()
    print("audit chain intact" if ok else f"AUDIT CHAIN BROKEN at event {bad}")
    return EXIT_OK if ok else EXIT_FAIL


def _register_operator_commands(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    def common(p: argparse.ArgumentParser, *, source: bool = False, semantic: bool = False) -> None:
        p.add_argument("--config", required=True, help="path to insightflow.yaml")
        p.add_argument("--tenant", default="default")
        p.add_argument("--user", help="acting user id (default: OS user)")
        p.add_argument("--role", action="append", help="acting role (repeatable)")
        p.add_argument("--timezone", default="UTC")
        if source:
            p.add_argument("--source", required=True, help="connector id from config")
        if semantic:
            p.add_argument("--semantic", help="semantic model YAML (default: semantic.paths[0])")

    p = sub.add_parser("connect", help="read-only / privilege check for a source")
    common(p, source=True)
    p.add_argument("--read-only-check", action="store_true", help="(default behaviour)")
    p.add_argument("--strict", action="store_true", help="exit 1 when warnings are found")
    p.set_defaults(func=_cmd_connect)

    p = sub.add_parser("discover", help="introspect a source into the catalog")
    common(p, source=True)
    p.set_defaults(func=_cmd_discover)

    p = sub.add_parser("lint", help="validate the semantic model (against a source catalog)")
    common(p, semantic=True)
    p.add_argument("--source", help="lint against this source's latest catalog")
    p.set_defaults(func=_cmd_lint)

    p = sub.add_parser("migrate", help="apply metadata store migrations")
    p.add_argument("--config", required=True)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=_cmd_migrate)

    p = sub.add_parser("backup", help="consistent snapshot of the metadata store")
    common(p)
    p.add_argument("--dest", required=True)
    p.set_defaults(func=_cmd_backup)

    p = sub.add_parser("compile", help="compile an IR JSON document to SQL (no execution)")
    common(p, source=True, semantic=True)
    p.add_argument("--ir", required=True, help="IR JSON file")
    p.add_argument("--now", help="ISO timestamp with offset used for relative ranges")
    p.set_defaults(func=_cmd_compile)

    p = sub.add_parser("metric-test", help="run golden metric tests on a source")
    common(p, source=True, semantic=True)
    p.add_argument("--metric", action="append", help="limit to metric id (repeatable)")
    p.set_defaults(func=_cmd_metric_test)

    p = sub.add_parser("certify", help="approve a metric whose golden tests pass")
    common(p, semantic=True)
    p.add_argument("--metric", required=True)
    p.add_argument("--note")
    p.set_defaults(func=_cmd_certify)

    for name, func, help_ in (
        ("ask", _cmd_ask, "ask a business question"),
        ("explain", _cmd_explain, "show how a question would be routed"),
    ):
        p = sub.add_parser(name, help=help_)
        common(p)
        p.add_argument("question")
        if name == "ask":
            p.add_argument("--source", help="connector id (default: first connector)")
            p.add_argument("--json", action="store_true", help="print the full response contract")
        p.set_defaults(func=func)

    p = sub.add_parser("index-values", help="build the value index from a source (governance)")
    common(p, source=True)
    p.add_argument("--dimension", action="append", help="limit to dimension id (repeatable)")
    p.set_defaults(func=_cmd_index_values)

    p = sub.add_parser("load-vql", help="load owner-approved verified queries (governance)")
    common(p)
    p.add_argument("--file", help="YAML with a verified_queries list (default: vql.paths)")
    p.set_defaults(func=_cmd_load_vql)

    p = sub.add_parser("audit-verify", help="verify the audit log hash chain")
    p.add_argument("--config", required=True)
    p.set_defaults(func=_cmd_audit_verify)

    ev = sub.add_parser("eval", help="golden-corpus evaluation (EV-01..EV-07)")
    evs = ev.add_subparsers(dest="eval_command", required=True)
    p = evs.add_parser("run", help="run the golden corpus offline against pack fixtures")
    p.add_argument("--pack", action="append", help="pack id (repeatable; default: all packs)")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--size", choices=("tiny", "small", "medium"), default="tiny")
    p.add_argument("--out", default=".insightflow/eval", help="report directory")
    p.add_argument("--workdir", help="where fixture databases are written (default: temp dir)")
    p.add_argument("--baseline", help="outcomes.json of a previous run: block on regressions")
    p.add_argument("--waivers", help="file with one waived 'CASE|language' per line (EV-05)")
    p.add_argument("--case", action="append", help="only cases whose id starts with this")
    p.set_defaults(func=_cmd_eval_run)

    pk = sub.add_parser("pack", help="domain packs (Part XVI)")
    pks = pk.add_subparsers(dest="pack_command", required=True)
    p = pks.add_parser("lint", help="lint a pack against its own seeded fixture")
    p.add_argument("pack")
    p.add_argument("--seed", type=int, default=42)
    p.set_defaults(func=_cmd_pack_lint)
    p = pks.add_parser("generate", help="write a pack fixture to SQLite and DuckDB")
    p.add_argument("pack")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--size", choices=("tiny", "small", "medium"), default="tiny")
    p.add_argument("--out", required=True, help="output directory")
    p.set_defaults(func=_cmd_pack_generate)

    docs = sub.add_parser("documents", help="document index for RAG (§46-§52)")
    docss = docs.add_subparsers(dest="documents_command", required=True)
    p = docss.add_parser("ingest", help="ingest a file or sync a directory (governance)")
    common(p)
    p.add_argument("path")
    p.add_argument(
        "--remove-missing", action="store_true", help="drop documents whose files are gone"
    )
    p.add_argument("--collection", help="collection for a single file without front matter")
    p.set_defaults(func=_cmd_documents_ingest)
    p = docss.add_parser("list", help="list document versions (governance)")
    common(p)
    p.set_defaults(func=_cmd_documents_list)

    cal = sub.add_parser("calibration", help="confidence calibration (IF-SYS-111)")
    cals = cal.add_subparsers(dest="calibration_command", required=True)
    p = cals.add_parser("install", help="store a fitted calibration and make it active")
    common(p)
    p.add_argument("file", help="calibration.json written by 'insightflow eval run'")
    p.add_argument("--source-note", default="eval run", help="where the calibration came from")
    p.set_defaults(func=_cmd_calibration_install)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
