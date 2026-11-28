"""Scheduled digests (IF-SYS-117-V01..V04)."""

from __future__ import annotations

import email
import hashlib
import hmac
import json
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import yaml

from insightflow.cli.main import main
from insightflow.jobs import digests as dg
from tests.integration.jobs.sinks import smtp, webhook

IST = ZoneInfo("Asia/Kolkata")


def _recipients(
    env: Any, personas: tuple[str, ...] = ("frontline", "manager", "vp")
) -> list[dict[str, Any]]:
    principals = env.pack.meta["principals"]
    return [
        {"tenant_id": env.certifier().tenant_id, "user_id": principals[p]["user"], "roles": principals[p]["roles"], "email": f"{p}@example.invalid"}
        for p in personas
    ]  # fmt: skip


def _digest(env: Any, delivery: dict[str, Any], **kw: Any) -> dg.Digest:
    doc = {
        "id": "monthly_ops",
        "title": "Monthly operations brief",
        "kpis": ["net_sales", "orders", "aov"],
        "breakdowns": [{"metric": "net_sales", "by": "outlet", "top": 5}],
        "cadence": {"every": "month", "day": 1, "at": "08:00", "timezone": "Asia/Kolkata"},
        "recipients": _recipients(env),
        "delivery": delivery,
    }
    doc.update(kw)
    return dg.Digest.model_validate(doc)


# -- V01: definitions, cadence and lint -------------------------------------------------------


@pytest.mark.parametrize(
    ("cadence", "now", "due", "key", "start", "end"),
    [
        ({"every": "day", "at": "07:30", "timezone": "Asia/Kolkata"}, datetime(2026, 10, 15, 2, 0, tzinfo=UTC), datetime(2026, 10, 15, 7, 30, tzinfo=IST), "2026-10-14", date(2026, 10, 14), date(2026, 10, 15)),
        ({"every": "day", "at": "09:00", "timezone": "Asia/Kolkata"}, datetime(2026, 10, 15, 2, 0, tzinfo=UTC), datetime(2026, 10, 14, 9, 0, tzinfo=IST), "2026-10-13", date(2026, 10, 13), date(2026, 10, 14)),
        ({"every": "week", "weekday": "mon", "timezone": "Asia/Kolkata"}, datetime(2026, 10, 15, 12, tzinfo=IST), datetime(2026, 10, 12, 8, tzinfo=IST), "2026-W41", date(2026, 10, 5), date(2026, 10, 12)),
        ({"every": "month", "day": 1, "timezone": "Asia/Kolkata"}, datetime(2026, 10, 15, 12, tzinfo=IST), datetime(2026, 10, 1, 8, tzinfo=IST), "2026-09", date(2026, 9, 1), date(2026, 10, 1)),
        ({"every": "month", "day": 20, "timezone": "UTC"}, datetime(2026, 10, 15, tzinfo=UTC), datetime(2026, 9, 20, 8, tzinfo=UTC), "2026-08", date(2026, 8, 1), date(2026, 9, 1)),
        ({"every": "month", "day": 1, "timezone": "UTC"}, datetime(2026, 1, 3, tzinfo=UTC), datetime(2026, 1, 1, 8, tzinfo=UTC), "2025-12", date(2025, 12, 1), date(2026, 1, 1)),
    ],
)  # fmt: skip
def test_cadence_and_period(
    cadence: dict[str, Any], now: datetime, due: datetime, key: str, start: date, end: date
) -> None:
    c = dg.Cadence.model_validate(cadence)
    got = dg.last_due(c, now)
    assert got == due
    p = dg.period_for(c, got)
    assert (p.key, p.start, p.end) == (key, start, end)
    assert p.prev_end == p.start
    if c.every != "month":  # months differ in length; days and weeks do not
        assert (p.end - p.start) == (p.prev_end - p.prev_start)
    else:
        assert p.prev_start.day == 1 and p.prev_start.month != p.start.month


def test_lint_catches_every_reference_and_hook_problem(kit_env: Any) -> None:
    env = kit_env
    bad = _digest(
        env,
        {
            "kind": "webhook",
            "url": "http://93.184.216.34/hook",
            "secret_env": "IF_TEST_UNSET_SECRET",
        },
        kpis=["net_sales", "nope_metric"],
        breakdowns=[{"metric": "net_sales", "by": "nope_dim"}],
        recipients=[*_recipients(env, ("vp",)), *_recipients(env, ("vp",))],
    )
    issues = dg.lint(env.client, [bad], env.certifier())
    text = "\n".join(issues)
    assert "unknown metric 'nope_metric'" in text
    assert "unknown dimension 'nope_dim'" in text
    assert "listed twice" in text
    assert "not loopback or private" in text
    assert "IF_TEST_UNSET_SECRET is not set" in text
    mail = _digest(env, {"kind": "mail", "sender": "bi@example.invalid", "host": "93.184.216.34"}, recipients=[{"tenant_id": "t", "user_id": "u", "roles": ["vp"]}])  # fmt: skip
    assert any("has no email" in i for i in dg.lint(env.client, [mail], env.certifier()))
    assert any("mail relay" in i for i in dg.lint(env.client, [mail], env.certifier()))
    ok = _digest(env, {"kind": "file", "dir": "out"})
    assert dg.lint(env.client, [ok], env.certifier()) == []


def test_load_rejects_malformed_and_duplicate_definitions(tmp_path: Path) -> None:
    f = tmp_path / "d.yaml"
    f.write_text(yaml.safe_dump({"digests": [{"id": "Bad Id", "title": "x"}]}))
    with pytest.raises(dg.DigestError):
        dg.load([f])
    one = {"id": "a", "title": "A", "kpis": ["net_sales"], "cadence": {"every": "day"}, "recipients": [{"tenant_id": "t", "user_id": "u"}], "delivery": {"kind": "file", "dir": "o"}}  # fmt: skip
    f.write_text(yaml.safe_dump({"digests": [one, one]}))
    with pytest.raises(dg.DigestError, match="duplicate"):
        dg.load([f])


# -- V02: each recipient's own policy; nothing shared ------------------------------------------


def _cells(html: str) -> list[str]:
    return re.findall(r'<td class="n">([^<]*)</td>', html)


def test_each_recipient_gets_their_own_scope(kit_env: Any, tmp_path: Path) -> None:
    env = kit_env
    d = _digest(env, {"kind": "file", "dir": "out"})
    res = dg.run(env.client, d, now=env.now, base_dir=tmp_path, sleep=lambda s: None)
    assert res.ok and [r.status for r in res.results] == ["delivered"] * 3
    pages = {r.recipient: Path(r.target).read_text() for r in res.results}
    outlets = {
        u: set(re.findall(r"<td>(Koramangala|Indiranagar|Bandra|Powai|Baner)</td>", t))
        for u, t in pages.items()
    }
    assert outlets["fl.koramangala"] == {"Koramangala"}
    assert outlets["mgr.south"] == {"Koramangala", "Indiranagar"}
    assert outlets["vp.ops"] == {"Koramangala", "Indiranagar", "Bandra", "Powai", "Baner"}
    # Each KPI equals that recipient's own governed query, run independently.
    for r, page in zip(d.recipients, pages.values(), strict=True):
        ctx = r.context("Asia/Kolkata")
        own = env.client.execute_document(
            dg.kpi_document(d, "net_sales", res.period), ctx, now=env.now
        )
        from insightflow.normalize.numbers import display

        assert _cells(page)[0] == display(own.kpis[0].value, "currency", "INR", "en-IN")
    assert len({_cells(p)[0] for p in pages.values()}) == 3  # three scopes, three totals


def test_a_recipient_who_sees_nothing_gets_nothing(kit_env: Any, tmp_path: Path) -> None:
    env = kit_env
    nobody = [{"tenant_id": env.certifier().tenant_id, "user_id": "intern", "roles": ["x"]}]
    d = _digest(env, {"kind": "file", "dir": "out"}, id="nobody_digest", recipients=nobody)
    res = dg.run(env.client, d, now=env.now, base_dir=tmp_path)
    assert [r.status for r in res.results] == ["skipped"]
    assert not list(tmp_path.rglob("*.html"))


# -- V03: rendering is local and self-contained -------------------------------------------------


def test_rendering_is_self_contained_and_escaped(kit_env: Any, tmp_path: Path) -> None:
    env = kit_env
    d = _digest(env, {"kind": "file", "dir": "out"}, id="xss_digest", title="Brief <script>alert(1)</script>", recipients=_recipients(env, ("vp",)))  # fmt: skip
    res = dg.run(env.client, d, now=env.now, base_dir=tmp_path)
    page = Path(res.results[0].target).read_text()
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert re.findall(r"https?://[^\"' ]+", page) == [
        "http://www.w3.org/2000/svg"
    ]  # namespace only
    assert "<link" not in page and "<img" not in page and "@import" not in page
    assert (
        '<svg xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Net sales by outlet"'
        in page
    )


# -- V04: delivery, idempotency and retries ----------------------------------------------------


def test_file_delivery_is_idempotent(kit_env: Any, tmp_path: Path) -> None:
    env = kit_env
    d = _digest(env, {"kind": "file", "dir": "out"}, id="idem_file")
    first = dg.run(env.client, d, now=env.now, base_dir=tmp_path)
    again = dg.run(env.client, d, now=env.now, base_dir=tmp_path)
    assert [r.status for r in again.results] == ["already_delivered"] * 3
    assert [r.key for r in again.results] == [r.key for r in first.results]
    forced = dg.run(env.client, d, now=env.now, base_dir=tmp_path, force=True)
    assert [r.status for r in forced.results] == ["delivered"] * 3


def test_webhook_retries_with_one_idempotency_key_and_a_signature(
    kit_env: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = kit_env
    monkeypatch.setenv("IF_TEST_HOOK_SECRET", "k" * 32)
    sleeps: list[float] = []
    with webhook(fail_first=2) as (url, got):
        d = _digest(env, {"kind": "webhook", "url": url, "secret_env": "IF_TEST_HOOK_SECRET"}, id="hook_digest", recipients=_recipients(env, ("manager",)))  # fmt: skip
        assert dg.lint(env.client, [d], env.certifier()) == []
        res = dg.run(
            env.client,
            d,
            now=env.now,
            base_dir=tmp_path,
            max_attempts=3,
            backoff_s=0.5,
            sleep=sleeps.append,
        )
    r = res.results[0]
    assert (r.status, r.attempts) == ("delivered", 3)
    assert sleeps == [0.5, 1.0]  # exponential backoff
    keys = {g["headers"]["idempotency-key"] for g in got}
    assert keys == {r.key}
    body = got[-1]["body"]
    sig = "sha256=" + hmac.new(b"k" * 32, body, hashlib.sha256).hexdigest()
    assert got[-1]["headers"]["x-insightflow-signature"] == sig
    doc = json.loads(body)
    assert doc["period"]["key"] == "2026-09" and doc["kpis"][0]["metric_id"] == "net_sales"
    assert "<h1>Monthly operations brief</h1>" in doc["html"]


def test_failed_delivery_is_recorded_and_retried_on_the_next_run(
    kit_env: Any, tmp_path: Path
) -> None:
    env = kit_env
    with webhook(always_fail=True) as (url, _got):
        d = _digest(env, {"kind": "webhook", "url": url}, id="failing_hook", recipients=_recipients(env, ("vp",)))  # fmt: skip
        res = dg.run(
            env.client, d, now=env.now, base_dir=tmp_path, max_attempts=2, sleep=lambda s: None
        )
    assert not res.ok
    assert res.results[0].status == "failed" and res.results[0].attempts == 2
    assert "HTTPError" in (res.results[0].error or "") and "500" in (res.results[0].error or "")
    with webhook() as (url2, got2):
        d2 = d.model_copy(update={"delivery": dg.WebhookDelivery(kind="webhook", url=url2)})
        res2 = dg.run(env.client, d2, now=env.now, base_dir=tmp_path, sleep=lambda s: None)
    assert res2.results[0].status == "delivered" and len(got2) == 1
    row = next(x for x in env.client.store().deliveries(env.certifier().tenant_id, "failing_hook"))
    assert row["status"] == "delivered" and row["attempts"] == 3  # 2 failed + 1 delivered


def test_mail_delivery_through_the_host_relay(kit_env: Any, tmp_path: Path) -> None:
    env = kit_env
    with smtp() as (port, messages):
        d = _digest(env, {"kind": "mail", "sender": "bi@example.invalid", "host": "127.0.0.1", "port": port}, id="mail_digest")  # fmt: skip
        assert dg.lint(env.client, [d], env.certifier()) == []
        res = dg.run(env.client, d, now=env.now, base_dir=tmp_path)
    assert res.ok and len(messages) == 3
    m = email.message_from_string(messages[0]["data"])
    assert m["Subject"] == "Monthly operations brief: September 2026"
    assert m["X-InsightFlow-Idempotency-Key"] == res.results[0].key
    html_part = next(p for p in m.walk() if p.get_content_type() == "text/html")
    assert "Key metrics" in html_part.get_payload(decode=True).decode()


# -- CLI ---------------------------------------------------------------------------------------


def test_cli_lint_and_run_job(
    kit_env: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = kit_env
    doc = yaml.safe_load((env.workdir / "insightflow.yaml").read_text())
    cfg = doc["insightflow"]
    cfg["cache"]["path"] = str(tmp_path / "cache.duckdb")
    cfg["digests"] = {"paths": [str(tmp_path / "digests.yaml")]}
    d = _digest(env, {"kind": "file", "dir": str(tmp_path / "drop")}, id="cli_digest", recipients=_recipients(env, ("vp",)))  # fmt: skip
    (tmp_path / "digests.yaml").write_text(
        yaml.safe_dump({"digests": [json.loads(d.model_dump_json())]})
    )
    path = tmp_path / "insightflow.yaml"
    path.write_text(yaml.safe_dump(doc))
    gov = ["--user", "gov", "--role", "governance"]
    assert main(["digest", "lint", "--config", str(path), *gov]) == 0
    assert "1 digests, 0 issues" in capsys.readouterr().out
    now = env.now.isoformat()
    assert main(["run-job", "--config", str(path), "digest:cli_digest", "--now", now, *gov]) == 0
    assert "cli_digest 2026-09 vp.ops: delivered" in capsys.readouterr().out
    assert main(["run-job", "--config", str(path), "--due", "--now", now, *gov]) == 0
    assert "no digest is due" in capsys.readouterr().out  # due on the 1st; now is the 15th
    on_the_first = datetime(2026, 10, 1, 9, tzinfo=IST).isoformat()
    assert main(["run-job", "--config", str(path), "--due", "--now", on_the_first, *gov]) == 0
    assert "already_delivered" in capsys.readouterr().out
    assert main(["run-job", "--config", str(path), "digest:missing", "--now", now, *gov]) == 1
    assert (tmp_path / "drop" / "cli_digest" / "2026-09" / "vp.ops.html").is_file()
