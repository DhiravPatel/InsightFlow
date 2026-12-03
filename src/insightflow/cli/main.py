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
from typing import TYPE_CHECKING, Any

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


def _cmd_restore(args: argparse.Namespace) -> int:
    from insightflow.catalog.store import MetadataStore, restore

    loaded = load_config(args.config)
    target = loaded.resolve_path(loaded.config.metadata.path)
    aside = restore(args.source_file, target)
    MetadataStore(target).open().close()  # migrates an older backup; proves it opens
    if aside is not None:
        print(f"previous store moved to {aside}")
    print(f"metadata store restored from {args.source_file}")
    return EXIT_OK


def _cmd_bugreport(args: argparse.Namespace) -> int:
    from insightflow.cli import bugreport

    loaded = load_config(args.config)
    from datetime import UTC, datetime

    out = Path(args.out or f"insightflow-bugreport-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.zip")
    try:
        path = bugreport.build(loaded, out)
    except FileExistsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAIL
    print(f"bug report written to {path} (redacted; review it before sharing)")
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


def _cmd_dashboard(args: argparse.Namespace) -> int:
    """DB-01/02: list, show (re-run under the --user's policy) or build a persona dashboard."""
    import json
    from datetime import datetime

    now = datetime.fromisoformat(args.now) if getattr(args, "now", None) else None
    with _client(args) as client:
        ctx = _cli_ctx(args)
        if args.dashboard_command == "list":
            for d in client.dashboards(ctx):
                owner = ", owner" if d.owner else ""
                print(f"  {d.dashboard_id}  {d.title}  ({d.kind}, {d.tiles} tiles{owner})")
            return EXIT_OK
        if args.dashboard_command == "persona":
            print(client.persona_dashboard(ctx))
            return EXIT_OK
        view = client.dashboard(ctx, args.dashboard_id, now=now)
    if args.json:
        print(json.dumps(view.model_dump(mode="json"), indent=2))
        return EXIT_OK
    print(f"{view.title} ({view.kind})")
    for t in view.tiles:
        flag = "" if t.certified or t.status != "answered" else " [uncertified]"
        print(f"  - {t.title}: {t.answer}{flag}")
    return EXIT_OK


def _cmd_peers(args: argparse.Namespace) -> int:
    """OH-05: anonymized peer benchmark for the --user."""
    from datetime import datetime

    now = datetime.fromisoformat(args.now) if args.now else None
    with _client(args) as client:
        b = client.peer_benchmark(_cli_ctx(args), args.metric, period=args.period, now=now)
    print(b.answer)
    for st in b.standings:
        print(f"  {st.member}: {st.bucket}")
    return EXIT_OK


def _cmd_eval_private(args: argparse.Namespace) -> int:
    """EV-06: adopter cases on the adopter's own host; the report stays local (0600)."""
    from datetime import date, datetime

    from insightflow.api.client import InsightFlow
    from insightflow.config.loader import load_config
    from insightflow.errors import InsightFlowError
    from insightflow.eval import private

    now: datetime | date | None = None
    if args.now:
        try:  # "2026-11-01" or "2026-11-01T09:00" are read in each case principal's zone
            now = datetime.fromisoformat(args.now) if "T" in args.now or " " in args.now else (
                date.fromisoformat(args.now)
            )  # fmt: skip
        except ValueError:
            print(f"error: --now {args.now!r} is not an ISO date or time", file=sys.stderr)
            return EXIT_FAIL
    # The run never touches the live answer cache: a running app may hold its lock, and the
    # sandbox turns the cache off anyway. Only the config and a store backup are needed.
    loaded = load_config(args.config)
    doc = loaded.config.model_dump(mode="json")
    doc["cache"]["max_mb"] = 0
    with InsightFlow.from_mapping({"insightflow": doc}, base_dir=loaded.base_dir).open() as client:
        base = client.config.base_dir or Path.cwd()
        cases = Path(args.dir) if args.dir else base / "insightflow" / "eval"
        out = Path(args.out) if args.out else base / ".insightflow" / "eval-private"
        try:
            rep = private.run(
                client,
                cases,
                out,
                baseline=Path(args.baseline) if args.baseline else None,
                now=now,
                fit_calibration=Path(args.fit_calibration) if args.fit_calibration else None,
            )
        except InsightFlowError as exc:
            print(f"error: {exc.detail}", file=sys.stderr)
            return EXIT_FAIL
    if "calibration" in rep:
        c = rep["calibration"]
        if c["written"]:
            print(
                f"calibration fitted for {', '.join(c['routes_fitted'])} "
                f"(support {c['support']}, ECE {c['ece']}): {c['written']}; install it with "
                "'insightflow calibration install'"
            )
        else:
            print(f"calibration not fitted: needs {c['needs']} (support {c['support']})")
    acc = rep["accuracy"]
    print(
        f"{rep['passed']}/{rep['cases']} private cases passed"
        + (f" ({100 * acc:.1f}%)" if acc is not None else "")
        + f"; {len(rep['regressions'])} regressions; report: {out / 'report.md'}"
    )
    return 2 if rep["regressions"] else EXIT_OK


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
    variants: list[tuple[int, str]] = []
    for v in args.variant or ():
        seed_s, _, size_s = v.partition(":")
        if not seed_s.isdigit() or size_s not in ("tiny", "small", "medium"):
            print(f"error: --variant {v!r} must be SEED:tiny|small|medium", file=sys.stderr)
            return EXIT_FAIL
        variants.append((int(seed_s), size_s))
    runs, summary, calibration = run(
        packs,
        seed=args.seed,
        size=args.size,
        workdir=Path(args.workdir) if args.workdir else None,
        case_filter=(lambda c: c.id.startswith(prefixes)) if prefixes else None,
        variants=variants,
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


def _cmd_documents_refresh(args: argparse.Namespace) -> int:
    """ZC-OPS-07: the same incremental sync, in idle windows and under a CPU cap."""
    with _client(args) as client:
        out = client.refresh_documents(
            _cli_ctx(args),
            args.path,
            remove_missing=args.remove_missing,
            max_cpu_percent=args.max_cpu_percent,
            idle_after_s=args.idle_after,
        )
    rep = out.report
    for e in rep.errors:
        print(f"  error     {e}")
    print(
        f"{rep.count('added')} added, {rep.count('updated')} updated, "
        f"{rep.count('unchanged')} unchanged, {len(rep.removed)} removed, "
        f"{len(rep.errors)} errors; "
        f"{out.files} files, waited {out.waited_s:.1f} s for idle, throttled {out.slept_s:.1f} s, "
        f"CPU {out.cpu_percent:.0f}% of one core"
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


def _cmd_security_differencing(args: argparse.Namespace) -> int:
    """SEC2-06 across processes: replay the audit log's ask observations (exit 2 on findings)."""
    import json

    from insightflow.policy.differencing import scan_events

    with _client(args) as client:
        cfg = client.config.config
        rows = client.store().query(
            "SELECT tenant_id, actor, at, payload_json FROM audit_events "
            "WHERE action IN ('ask', 'execute') AND at >= ? ORDER BY seq",
            (args.since or "",),
        )
        events = [{"tenant_id": t, "actor": a, "payload": json.loads(p)} for t, a, _at, p in rows]
        findings = scan_events(events, min_group_size=cfg.privacy.min_group_size)
        for f in findings:
            print(f"{f.tenant_id}/{f.user_id}: {f.summary()} [{f.window}]")
            if client.alerts is not None:
                client.alerts.emit(
                    "security.differencing",
                    "critical",
                    f.summary(),
                    {"tenant_id": f.tenant_id, "user_id": f.user_id, "metric": f.metric,
                     "window": f.window, "hidden": dict(f.hidden), "source": "audit scan"},
                    dedupe_key=f"diff:{f.tenant_id}:{f.user_id}:{f.metric}:{f.window}",
                )  # fmt: skip
    print(f"{len(events)} audited queries scanned, {len(findings)} differencing finding(s)")
    return 2 if findings else EXIT_OK


def _cmd_audit_verify(args: argparse.Namespace) -> int:
    with _client(args) as client:
        ok, bad = client.verify_audit_chain()
    print("audit chain intact" if ok else f"AUDIT CHAIN BROKEN at event {bad}")
    return EXIT_OK if ok else EXIT_FAIL


def _cmd_sidecar(args: argparse.Namespace) -> int:
    """Topology T2 (VIII.4): serve the response contract over loopback or a Unix socket."""
    from insightflow.errors import InsightFlowError
    from insightflow.integrations.sidecar import check_bind, secrets_from_env, serve

    try:
        check_bind(None if args.uds else args.host, args.uds)
        secrets = secrets_from_env()
    except InsightFlowError as exc:
        print(f"error: {exc.detail}", file=sys.stderr)
        return EXIT_FAIL
    try:
        import starlette  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError:
        print("error: sidecar mode needs the [server] extra", file=sys.stderr)
        return EXIT_FAIL
    with _client(args) as client:
        where = args.uds or f"http://{args.host}:{args.port}"
        print(f"insightflow sidecar listening on {where} (contract 2.0)", file=sys.stderr)
        serve(
            client,
            host=args.host,
            port=args.port,
            uds=args.uds,
            secrets=secrets,
            source_id=args.source,
        )
    return EXIT_OK


def _cmd_openapi(args: argparse.Namespace) -> int:
    """IF-SYS-114-V05: OpenAPI 3.1 document of sidecar mode."""
    from insightflow.integrations.openapi import dumps

    text = dumps(args.server)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return EXIT_OK


def _cmd_mcp_serve(args: argparse.Namespace) -> int:
    """SEC2-13: MCP over stdio only, identity from ``mcp.identity`` in the config."""
    from insightflow.errors import InsightFlowError
    from insightflow.integrations.mcp import McpServer, identity_from_config

    with _client(args) as client:
        try:
            identity = identity_from_config(client)
        except InsightFlowError as exc:
            print(f"error: {exc.detail}", file=sys.stderr)
            return EXIT_FAIL
        print(
            f"insightflow mcp: stdio, acting as {identity.tenant_id}/{identity.user_id}",
            file=sys.stderr,
        )
        McpServer(client, identity).serve()
    return EXIT_OK


def _cmd_init(args: argparse.Namespace) -> int:
    """IF-SYS-114-V01: zero-cost config, starter model and deny-by-default policy."""
    from insightflow.cli.scaffold import ScaffoldError, init_project

    directory = Path(args.dir)
    try:
        done = init_project(
            directory,
            dsn=args.dsn,
            kind=args.kind,
            source_id=args.source_id,
            mode=args.mode,
            force=args.force,
            locale=args.locale,
        )
    except ScaffoldError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAIL
    load_config(directory / "insightflow.yaml")  # the generated config must validate
    for p in done.written:
        print(f"wrote {p}")
    print(
        "next: insightflow connect --config insightflow.yaml --source "
        f"{args.source_id} --read-only-check"
    )
    return EXIT_OK


def _cmd_suggest(args: argparse.Namespace) -> int:
    """XIII.2 step 5: draft a semantic model from a domain pack over the discovered catalog."""
    import yaml as _yaml

    from insightflow.packs import load_pack
    from insightflow.packs.suggest import suggest

    pack = load_pack(args.pack)
    mapping = _yaml.safe_load(Path(args.map).read_text(encoding="utf-8")) if args.map else None
    with _client(args) as client:
        catalog = client.catalog(_cli_ctx(args), args.source)
    if catalog is None:
        print(
            f"error: no catalog for source {args.source!r}; run `insightflow discover` first",
            file=sys.stderr,
        )
        return EXIT_FAIL
    fixture = (
        (args.golden_from_fixture, args.size) if args.golden_from_fixture is not None else None
    )
    report = suggest(pack, catalog, mapping, golden_from_fixture=fixture)
    out = Path(args.out)
    if out.exists() and not args.force:
        print(f"error: {out} exists (use --force)", file=sys.stderr)
        return EXIT_FAIL
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report.model_text, encoding="utf-8")
    print(report.render())
    print(f"wrote {out}")
    return EXIT_OK if report.ok else EXIT_FAIL


def _load_digests(client: InsightFlow) -> list[Any]:
    from insightflow.jobs import digests

    paths = [client.config.resolve_path(p) for p in client.config.config.digests.paths]
    return digests.load(paths)


def _cmd_digest_lint(args: argparse.Namespace) -> int:
    """IF-SYS-117-V01: validate digest definitions against the model and profile."""
    from insightflow.errors import InsightFlowError
    from insightflow.jobs import digests

    with _client(args) as client:
        try:
            defs = _load_digests(client)
        except InsightFlowError as exc:
            print(f"error: {exc.detail}", file=sys.stderr)
            return EXIT_FAIL
        issues = digests.lint(client, defs, _cli_ctx(args))
    for i in issues:
        print(f"  {i}")
    print(f"{len(defs)} digests, {len(issues)} issues")
    return EXIT_FAIL if issues else EXIT_OK


def _cmd_run_job(args: argparse.Namespace) -> int:
    """T4: run a digest now (``digest:<id>``) or every digest that is due (``--due``)."""
    from datetime import UTC, datetime

    from insightflow.errors import InsightFlowError
    from insightflow.jobs import digests

    now = datetime.fromisoformat(args.now) if args.now else datetime.now(UTC)
    if now.tzinfo is None:
        print("error: --now must include a UTC offset", file=sys.stderr)
        return EXIT_FAIL
    if args.job == "purge-conversations":  # IF-SYS-031: drop expired follow-up state
        with _client(args) as client:
            n = client.purge_conversations()
        print(f"purge-conversations: {n} expired conversations removed")
        return EXIT_OK
    if args.job == "warm-cache":  # IF-SYS-112-V04: persona tiles into the cache, CPU-capped
        with _client(args) as client:
            rep = client.warm_cache(now=now)
        if not rep["enabled"]:
            print(f"warm-cache skipped: {rep['reason']}")
            return EXIT_OK
        print(
            f"warm-cache: {rep['tiles']} tiles for {len(rep['principals'])} principals, "
            f"{rep['errors']} errors, {rep['cache_bytes_added']} bytes added, "
            f"CPU {rep['cpu_percent']}% (cap {rep['max_cpu_percent']}%)"
        )
        return EXIT_FAIL if rep["errors"] else EXIT_OK
    with _client(args) as client:
        try:
            defs = _load_digests(client)
        except InsightFlowError as exc:
            print(f"error: {exc.detail}", file=sys.stderr)
            return EXIT_FAIL
        issues = digests.lint(client, defs, _cli_ctx(args))
        if issues:
            for i in issues:
                print(f"  {i}", file=sys.stderr)
            print("error: digest definitions do not lint; nothing was sent", file=sys.stderr)
            return EXIT_FAIL
        if args.due:
            chosen = [d for d in defs if digests.due_now(d, now)]
        else:
            if not args.job or not args.job.startswith("digest:"):
                print("error: give digest:<id> or --due", file=sys.stderr)
                return EXIT_FAIL
            chosen = [d for d in defs if d.id == args.job.split(":", 1)[1]]
            if not chosen:
                print(f"error: no digest {args.job!r}", file=sys.stderr)
                return EXIT_FAIL
        cfg = client.config.config.digests
        ok = True
        for d in chosen:
            res = digests.run(
                client,
                d,
                now=now,
                base_dir=client.config.base_dir,
                max_attempts=cfg.max_attempts,
                backoff_s=cfg.retry_backoff_s,
                force=args.force,
            )
            ok = ok and res.ok
            for r in res.results:
                extra = f" after {r.attempts} attempt(s)" if r.attempts else ""
                err = f": {r.error}" if r.error else ""
                print(f"{d.id} {res.period.key} {r.recipient}: {r.status}{extra}{err}")
        if not chosen:
            print("no digest is due")
    return EXIT_OK if ok else EXIT_FAIL


def _now_arg(args: argparse.Namespace) -> Any:
    from datetime import datetime

    if not getattr(args, "now", None):
        return None
    now = datetime.fromisoformat(args.now)
    if now.tzinfo is None:
        raise SystemExit("error: --now must include a UTC offset")
    return now


def _cmd_feedback_triage(args: argparse.Namespace) -> int:
    """IF-SYS-118-V02: negative feedback clustered for owner review."""
    import json

    with _client(args) as client:
        clusters = client.feedback_triage(_cli_ctx(args))
    if args.json:
        print(json.dumps(clusters, indent=1, default=str))
        return EXIT_OK
    for c in clusters:
        print(
            f"{c['count']:4d} x  {c['reason']:<14} "
            f"{','.join(c['metric_ids']) or '-':<24} {c['ir_shape']}"
        )
        for e in c["examples"][:3]:
            extra = f"  -> {e['corrected']}" if e["corrected"] else ""
            print(f"        {e['question']!r}{extra}")
    print(f"{len(clusters)} clusters")
    return EXIT_OK


def _cmd_fix(args: argparse.Namespace) -> int:
    """IF-SYS-118-V03/V04: propose, list, approve (regression-guarded) or reject fixes."""
    import json

    import yaml as _yaml

    from insightflow.improve import fixes

    with _client(args) as client:
        ctx = _cli_ctx(args)
        if args.fix_command == "propose":
            doc = _yaml.safe_load(Path(args.file).read_text(encoding="utf-8"))
            fix = fixes.propose(
                client, ctx, doc["kind"], doc["payload"], doc["case"],
                cluster_key=doc.get("cluster_key"), request_ids=tuple(doc.get("request_ids", ())),
            )  # fmt: skip
            print(f"proposed {fix['fix_id']} ({fix['kind']}); judged by {fix['case_id']}")
            return EXIT_OK
        if args.fix_command == "list":
            for f in client.store().fixes(ctx.tenant_id, args.status):
                print(f"{f['fix_id']}  {f['status']:<9} {f['kind']:<19} by {f['proposed_by']}")
            return EXIT_OK
        if args.fix_command == "approve":
            done = fixes.approve(client, ctx, args.fix_id, now=_now_arg(args))
            rep = done["replay"]
            print(f"{done['fix_id']}: {done['status']}")
            print(
                f"  corpus before {rep['before']['passed']}/{rep['before']['cases']}, "
                f"after {rep['after']['passed']}/{rep['after']['cases']}"
            )
            print(
                f"  regressions: {rep['regressions'] or 'none'}; fix case: "
                + ("pass" if rep["fix_case"]["passed"] else "FAIL " + rep["fix_case"]["detail"])
            )
            if args.json:
                print(json.dumps(rep, indent=1, default=str))
            return EXIT_OK if done["status"] == "active" else EXIT_FAIL
        done = fixes.reject(client, ctx, args.fix_id)
        print(f"{done['fix_id']}: {done['status']}")
    return EXIT_OK


def _cmd_corpus(args: argparse.Namespace) -> int:
    """ACC-M19: the adopter corpus and its drift replay."""
    import json

    import yaml as _yaml

    from insightflow.improve import corpus, drift

    with _client(args) as client:
        ctx = _cli_ctx(args)
        if args.corpus_command == "add":
            doc = _yaml.safe_load(Path(args.file).read_text(encoding="utf-8")) or {}
            for r in corpus.add(client, ctx, doc.get("cases", []), now=_now_arg(args)):
                print(
                    f"{r['case_id']}: {r['status']}" + (f" ({r['detail']})" if r["detail"] else "")
                )
            return EXIT_OK
        if args.corpus_command == "list":
            for c in client.store().cases(ctx.tenant_id, args.status):
                print(f"{c['case_id']}  {c['status']:<11} {c['source']:<22} {c['question']!r}")
            return EXIT_OK
        if args.corpus_command == "revalidate":
            for r in corpus.revalidate(client, ctx, now=_now_arg(args)):
                print(
                    f"{r['case_id']}: "
                    + ("active" if r["passed"] else "still failing: " + r["detail"])
                )
            return EXIT_OK
        report = drift.run(client, ctx, now=_now_arg(args), refit=args.refit)
    acc = report["accuracy"]
    print(
        f"{report['passed']}/{report['cases']} cases pass"
        + (f" ({acc:.1%})" if acc is not None else "")
    )
    print(f"ECE: {report['ece'] if report['ece'] is not None else 'not judged (too few cases)'}")
    for a in report["alerts"]:
        print(f"ALERT {a['kind']}: {json.dumps({k: v for k, v in a.items() if k != 'kind'})}")
    return 2 if report["alerts"] else EXIT_OK


def _cmd_studio(args: argparse.Namespace) -> int:
    """T3: local review UI on loopback (metrics, feedback triage, fixes, drift, ask)."""
    import secrets

    from insightflow.errors import InsightFlowError
    from insightflow.integrations.sidecar import check_bind

    try:
        check_bind(args.host, None)
        import uvicorn

        from insightflow.integrations.studio import create_studio
    except (InsightFlowError, ImportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_FAIL
    token = secrets.token_urlsafe(32)
    bundle = Path(args.ui_bundle) if args.ui_bundle else None
    if bundle is None:
        guess = Path(__file__).resolve().parents[3] / "packages" / "ui" / "dist" / "insight-ask.js"
        bundle = guess if guess.is_file() else None
    with _client(args) as client:
        operator = _cli_ctx(args)
        app = create_studio(client, operator, token=token, ui_bundle=bundle)
        url = f"http://{args.host}:{args.port}/login?token={token}"
        print(
            f"InsightFlow Studio for {operator.user_id} (loopback only). Open:\n  {url}",
            file=sys.stderr,
        )
        uvicorn.Server(
            uvicorn.Config(
                app, host=args.host, port=args.port, log_level="warning", server_header=False
            )
        ).run()
    return EXIT_OK


def _cmd_extract(args: argparse.Namespace) -> int:
    """T5 (IF-SYS-116): signing keys and signed, pre-filtered extracts for one principal."""
    from datetime import timedelta

    from insightflow.browser import extract

    if args.extract_command == "keygen":
        priv, pub = extract.generate_keypair(Path(args.out))
        print(f"private key (keep on the server, mode 0600): {priv}")
        print(f"public key (ship with the browser app): {pub}")
        return EXIT_OK
    with _client(args) as client:
        res = extract.build(
            client,
            _cli_ctx(args),
            source_id=args.source,
            out_dir=Path(args.out),
            private_key_pem=Path(args.key).read_bytes(),
            questions=args.question or None,
            ttl=timedelta(hours=args.ttl_hours),
            max_bytes=args.max_mb * 1024 * 1024,
            now=_now_arg(args),
        )
    m = res.manifest
    print(
        f"extract for {m['user_id']}: {len(m['queries'])} questions, {len(m['files'])} files, "
        f"{res.total_bytes} bytes, expires {m['expires_at']}"
    )
    for s_ in res.skipped:
        print(f"  skipped {s_['question']!r}: {s_['reason']}")
    return EXIT_OK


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

    p = sub.add_parser("sidecar", help="serve the ask API on loopback for non-Python backends (T2)")
    p.add_argument("--config", required=True, help="path to insightflow.yaml")
    p.add_argument("--host", default="127.0.0.1", help="loopback address (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--uds", help="listen on this Unix socket instead of TCP")
    p.add_argument("--source", help="default connector id (default: first configured)")
    p.set_defaults(func=_cmd_sidecar)

    mcp = sub.add_parser("mcp", help="Model Context Protocol server for local assistants")
    mcps = mcp.add_subparsers(dest="mcp_command", required=True)
    p = mcps.add_parser("serve", help="serve ask/list_metrics/get_definition over stdio")
    p.add_argument("--config", required=True, help="path to insightflow.yaml")
    p.set_defaults(func=_cmd_mcp_serve)

    p = sub.add_parser(
        "run-job",
        help="run a scheduled job: digest:<id>, warm-cache, purge-conversations, or --due (T4)",
    )
    common(p)
    p.add_argument("job", nargs="?", help="digest:<id>, warm-cache or purge-conversations")
    p.add_argument("--due", action="store_true", help="run every digest due in the last 24 h")
    p.add_argument("--now", help="ISO time with offset (default: now); for replays and tests")
    p.add_argument("--force", action="store_true", help="re-send already delivered periods")
    p.set_defaults(func=_cmd_run_job)

    dg = sub.add_parser("digest", help="scheduled digests (IF-SYS-117)")
    dgs = dg.add_subparsers(dest="digest_command", required=True)
    p = dgs.add_parser("lint", help="validate digest definitions")
    common(p)
    p.set_defaults(func=_cmd_digest_lint)

    fb = sub.add_parser("feedback", help="answer feedback (IF-SYS-118)")
    fbs = fb.add_subparsers(dest="feedback_command", required=True)
    p = fbs.add_parser("triage", help="cluster negative feedback for review (governance)")
    common(p)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_feedback_triage)

    fx = sub.add_parser("fix", help="fixes from feedback: propose, approve, reject (governance)")
    fxs = fx.add_subparsers(dest="fix_command", required=True)
    p = fxs.add_parser("propose", help="propose a fix from a YAML file {kind, payload, case}")
    common(p)
    p.add_argument("--file", required=True)
    p.set_defaults(func=_cmd_fix)
    p = fxs.add_parser("list", help="list fixes")
    common(p)
    p.add_argument("--status", choices=["proposed", "active", "blocked", "rejected"])
    p.set_defaults(func=_cmd_fix)
    for name, help_ in (
        ("approve", "replay the corpus, then activate if nothing regresses"),
        ("reject", "reject a fix"),
    ):
        p = fxs.add_parser(name, help=help_)
        common(p)
        p.add_argument("fix_id")
        p.add_argument("--now", help="ISO time with offset for the replay (default: now)")
        p.add_argument("--json", action="store_true")
        p.set_defaults(func=_cmd_fix)

    cp = sub.add_parser("corpus", help="adopter golden corpus and drift replay (ACC-M19)")
    cps = cp.add_subparsers(dest="corpus_command", required=True)
    p = cps.add_parser(
        "add", help="add cases from YAML {cases: [...]}; only passing ones go active"
    )
    common(p)
    p.add_argument("--file", required=True)
    p.add_argument("--now")
    p.set_defaults(func=_cmd_corpus)
    p = cps.add_parser("list", help="list corpus cases")
    common(p)
    p.add_argument("--status", choices=["candidate", "active", "quarantined"])
    p.set_defaults(func=_cmd_corpus)
    p = cps.add_parser("revalidate", help="re-check quarantined and candidate cases")
    common(p)
    p.add_argument("--now")
    p.set_defaults(func=_cmd_corpus)
    p = cps.add_parser("replay", help="drift replay; exit 2 on any alert (schedule weekly)")
    common(p)
    p.add_argument("--now")
    p.add_argument("--refit", action="store_true", help="re-fit calibration on calibration drift")
    p.set_defaults(func=_cmd_corpus)

    p = sub.add_parser("studio", help="local review UI on loopback (T3)")
    common(p)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8766)
    p.add_argument("--ui-bundle", help="path to insight-ask.js for the Ask page")
    p.set_defaults(func=_cmd_studio)

    ex = sub.add_parser("extract", help="browser-only profile extracts (T5)")
    exs = ex.add_subparsers(dest="extract_command", required=True)
    p = exs.add_parser("keygen", help="create an Ed25519 signing key pair")
    p.add_argument("--out", required=True)
    p.set_defaults(func=_cmd_extract)
    p = exs.add_parser("build", help="build a signed extract for the --user/--role principal")
    common(p, source=True)
    p.add_argument("--key", required=True, help="Ed25519 private key PEM")
    p.add_argument("--out", required=True)
    p.add_argument("--question", action="append", help="question to include (repeatable)")
    p.add_argument("--ttl-hours", type=float, default=8.0)
    p.add_argument("--max-mb", type=int, default=200)
    p.add_argument("--now")
    p.set_defaults(func=_cmd_extract)

    p = sub.add_parser("openapi", help="print the OpenAPI 3.1 document of sidecar mode")
    p.add_argument("--out", help="write to this file instead of stdout")
    p.add_argument("--server", default="http://127.0.0.1:8765", help="server URL to list")
    p.set_defaults(func=_cmd_openapi)

    p = sub.add_parser("init", help="create insightflow.yaml, a starter model and a policy")
    p.add_argument("--dir", default=".", help="project directory (default: current)")
    p.add_argument("--dsn", default="env:IF_DB_DSN", help="path, DSN or env:VAR (default)")
    p.add_argument(
        "--kind", default="sqlite", choices=["sqlite", "duckdb", "postgres", "mysql", "files"]
    )
    p.add_argument("--source-id", default="main")
    p.add_argument(
        "--locale", default="en-IN", help="en-IN/hi-IN default to an Apr-Mar fiscal year"
    )
    p.add_argument("--mode", default="embedded", choices=["embedded", "sidecar"])
    p.add_argument("--force", action="store_true", help="overwrite existing files")
    p.set_defaults(func=_cmd_init)

    p = sub.add_parser("suggest", help="draft a semantic model from a domain pack (Part XVI)")
    common(p, source=True)
    p.add_argument("--pack", required=True, help="pack id, e.g. rst, rtl, saas")
    p.add_argument("--map", help="YAML {tables: {pack: yours}, columns: {pack.col: your.col}}")
    p.add_argument("--out", default="semantic/model.yaml")
    p.add_argument("--force", action="store_true", help="overwrite --out")
    p.add_argument(
        "--golden-from-fixture",
        type=int,
        metavar="SEED",
        help="attach the pack's reference golden tests for its fixture with this seed "
        "(pilots on pack fixture data only; they fail on any other data)",
    )
    p.add_argument("--size", default="tiny", choices=["tiny", "small", "medium"])
    p.set_defaults(func=_cmd_suggest)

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

    p = sub.add_parser("bugreport", help="write a redacted diagnostics bundle (nothing is sent)")
    p.add_argument("--config", required=True, help="path to insightflow.yaml")
    p.add_argument("--out", help="zip file to write (default: ./insightflow-bugreport-<time>.zip)")
    p.set_defaults(func=_cmd_bugreport)

    p = sub.add_parser(
        "restore", help="replace the metadata store with a backup (stop hosts first)"
    )
    p.add_argument("--config", required=True, help="path to insightflow.yaml")
    p.add_argument("--from", dest="source_file", required=True, help="backup file")
    p.set_defaults(func=_cmd_restore)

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

    db = sub.add_parser(
        "dashboard", help="dashboards: tiles re-run under your own policy (DB-01/02)"
    )
    dbs = db.add_subparsers(dest="dashboard_command", required=True)
    p = dbs.add_parser("list", help="dashboards you own or that are shared with your roles")
    common(p)
    p.set_defaults(func=_cmd_dashboard)
    p = dbs.add_parser("persona", help="build 'my area' from your persona KPI set")
    common(p)
    p.set_defaults(func=_cmd_dashboard)
    p = dbs.add_parser("show", help="re-run every tile of a dashboard as you")
    common(p)
    p.add_argument("dashboard_id")
    p.add_argument("--now", help="ISO time to resolve relative periods (default: now)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_dashboard)
    p = sub.add_parser("peers", help="anonymized peer benchmark for a published metric (OH-05)")
    common(p)
    p.add_argument("metric")
    p.add_argument("--period", default="last_month")
    p.add_argument("--now", help="ISO time to resolve the period (default: now)")
    p.set_defaults(func=_cmd_peers)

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

    sec = sub.add_parser("security", help="security checks over the audit log (SEC2-06)")
    secs = sec.add_subparsers(dest="security_command", required=True)
    p = secs.add_parser("differencing", help="differencing heuristics; exit 2 on findings")
    p.add_argument("--config", required=True)
    p.add_argument("--since", help="ISO time; only asks audited at or after it")
    p.set_defaults(func=_cmd_security_differencing)

    p = sub.add_parser("audit-verify", help="verify the audit log hash chain")
    p.add_argument("--config", required=True)
    p.set_defaults(func=_cmd_audit_verify)

    ev = sub.add_parser("eval", help="golden-corpus evaluation (EV-01..EV-07)")
    evs = ev.add_subparsers(dest="eval_command", required=True)
    p = evs.add_parser(
        "private", help="run your own cases (./insightflow/eval/*.yaml) locally (EV-06)"
    )
    p.add_argument("--config", required=True)
    p.add_argument("--dir", help="case directory (default: insightflow/eval next to the config)")
    p.add_argument(
        "--out", help="report directory (default: .insightflow/eval-private next to the config)"
    )
    p.add_argument("--baseline", help="a previous outcomes.json: exit 2 on regressions")
    p.add_argument("--now", help="ISO time for cases that do not pin their own")
    p.add_argument(
        "--fit-calibration",
        help="also fit a confidence calibration on these cases and write it here (ACC-M16)",
    )
    p.set_defaults(func=_cmd_eval_private)

    p = evs.add_parser("run", help="run the golden corpus offline against pack fixtures")
    p.add_argument("--pack", action="append", help="pack id (repeatable; default: all packs)")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--size", choices=("tiny", "small", "medium"), default="tiny")
    p.add_argument("--out", default=".insightflow/eval", help="report directory")
    p.add_argument("--workdir", help="where fixture databases are written (default: temp dir)")
    p.add_argument("--baseline", help="outcomes.json of a previous run: block on regressions")
    p.add_argument("--waivers", help="file with one waived 'CASE|language' per line (EV-05)")
    p.add_argument("--case", action="append", help="only cases whose id starts with this")
    p.add_argument(
        "--variant",
        action="append",
        help="extra fixture SEED:SIZE pooled for calibration and ACC-T06 (repeatable)",
    )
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
    p = docss.add_parser(
        "refresh", help="incremental directory sync in idle windows under a CPU cap (ZC-OPS-07)"
    )
    common(p)
    p.add_argument("path")
    p.add_argument("--remove-missing", action="store_true")
    p.add_argument("--max-cpu-percent", type=int, help="default: retrieval.refresh")
    p.add_argument("--idle-after", type=float, help="seconds without queries before each file")
    p.set_defaults(func=_cmd_documents_refresh)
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
