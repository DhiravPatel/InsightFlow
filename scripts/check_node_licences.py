"""ZC-01 licence gate for the TypeScript workspace (M17; same policy as ``doctor --licences``).

Reads ``pnpm licenses list --json`` (every installed package of the workspace, runtime and
dev) and classifies each declared licence with the Python gate's SPDX evaluator
(``insightflow.config.licences``), so the two gates cannot drift. Undeclared or unparseable
licences fail unless ``licence-overrides.toml`` has a reviewed entry (``npm:<name>``); an
override can never turn a denied licence into an allowed one.

    .venv/bin/python scripts/check_node_licences.py            # runs pnpm
    .venv/bin/python scripts/check_node_licences.py --json F   # reads saved pnpm output
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from insightflow.config.licences import (  # noqa: E402
    Verdict,
    classify_expression,
    read_overrides,
)


def _pnpm_json() -> str:
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        raise SystemExit("pnpm not found; install the workspace first (make ts-install)")
    out = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [pnpm, "licenses", "list", "--json"], cwd=ROOT, check=True, capture_output=True, text=True
    )
    return out.stdout


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", type=Path, help="saved `pnpm licenses list --json` output")
    args = ap.parse_args(argv)
    data = json.loads(args.json.read_text() if args.json else _pnpm_json())
    overrides = read_overrides(ROOT / "licence-overrides.toml")
    rows, failures = [], []
    for declared, pkgs in sorted(data.items()):
        verdict = classify_expression(declared.strip("()") if declared else "")
        for p in pkgs:
            name = p["name"]
            for version in p.get("versions", [p.get("version", "?")]):
                used, how = declared, "declared"
                v = verdict
                if v is Verdict.UNKNOWN:
                    o = overrides.get(f"npm:{name}".lower())
                    if o is not None:
                        used, how, v = (
                            o.licence,
                            f"override ({o.reviewed})",
                            classify_expression(o.licence),
                        )
                rows.append((name, version, used, how, v))
                if v is not Verdict.ALLOWED:
                    failures.append((name, version, used, v))
    for name, version, used, how, v in sorted(rows):
        print(f"{v.value:8} {name}@{version}: {used} [{how}]")
    print(f"\n{len(rows)} package versions checked, {len(failures)} not allowed")
    for name, version, used, v in failures:
        print(f"NOT ALLOWED: {name}@{version} ({used}): {v.value}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
