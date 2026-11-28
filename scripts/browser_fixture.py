"""Builds the Playwright fixtures for @insightflow/browser (IF-SYS-116 parity and refusal tests).

Writes packages/browser/test/fixture/:
  public.jwk.json, other.jwk.json      the signing key's public half, and an unrelated key
  good/ manager/ frontline/            valid extracts (three principals)
  expired/                             signed, but expired
  tampered-manifest/, tampered-file/   one byte changed after signing
  expected.json                        the server's own answers, per principal and question
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

QUESTIONS = [
    "net sales last month",
    "net sales by outlet last month",
    "orders by channel last month",
    "top 3 items by net sales last month",
    "covers last month",
    "orders by daypart last month",
]


def plain(v: object) -> object:
    if isinstance(v, Decimal):
        return float(v)
    return v


def main() -> int:
    from insightflow.browser import extract as ex
    from insightflow.eval.environment import build
    from insightflow.packs import load_pack

    out = ROOT / "packages" / "browser" / "test" / "fixture"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        env = build(load_pack("rst"), Path(tmp) / "env")
        try:
            priv, pub = ex.generate_keypair(Path(tmp) / "keys")
            _p2, pub2 = ex.generate_keypair(Path(tmp) / "other")
            shutil.copy(pub, out / "public.jwk.json")
            shutil.copy(pub2, out / "other.jwk.json")
            future = datetime.now(UTC) + timedelta(days=30)
            expected: dict[str, dict[str, object]] = {}
            for name, persona in (
                ("good", "vp"),
                ("manager", "manager"),
                ("frontline", "frontline"),
            ):
                ctx = env.principal(persona)
                res = ex.build(
                    env.client,
                    ctx,
                    source_id="pos_duck",
                    out_dir=out / name,
                    private_key_pem=priv.read_bytes(),
                    questions=QUESTIONS,
                    now=env.now,
                    expires_at=future,
                )
                answers = {}
                for q in res.manifest["queries"]:
                    r = env.client.ask(q["question"], ctx, now=env.now)
                    answers[q["question"]] = {
                        "columns": list(r.data.columns),
                        "rows": [[plain(v) for v in row] for row in r.data.rows],
                    }
                expected[name] = answers
            ex.build(
                env.client,
                env.principal("vp"),
                source_id="pos_duck",
                out_dir=out / "expired",
                private_key_pem=priv.read_bytes(),
                questions=QUESTIONS[:1],
                now=env.now,
                expires_at=datetime.now(UTC) - timedelta(hours=1),
            )
            shutil.copytree(out / "good", out / "tampered-manifest")
            m = (out / "tampered-manifest" / "manifest.json").read_bytes()
            (out / "tampered-manifest" / "manifest.json").write_bytes(
                m.replace(b'"vp.ops"', b'"vp.opz"')
            )
            shutil.copytree(out / "good", out / "tampered-file")
            f = out / "tampered-file" / "bills.csv"
            data = bytearray(f.read_bytes())
            data[len(data) // 2] ^= 0xFF
            f.write_bytes(bytes(data))
            (out / "expected.json").write_text(json.dumps(expected, indent=1), encoding="utf-8")
        finally:
            env.close()
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
