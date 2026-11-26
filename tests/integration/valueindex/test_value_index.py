"""Value index (IF-SYS-102-V01..V05, VI-01..VI-06)."""

from __future__ import annotations

from typing import Any

import pytest

from insightflow.errors import AuthError, CompileError
from insightflow.valueindex import ValueIndex
from insightflow.valueindex.index import ValueIndexError


def vi(app: Any) -> ValueIndex:
    return app.client._values  # type: ignore[no-any-return]


def test_index_build_covers_only_eligible_dimensions(app: Any) -> None:
    dims = vi(app).dimensions("acme")
    assert set(dims) == {"outlet", "city", "channel", "daypart", "item", "category", "payment_mode"}
    assert "customer_name" not in dims  # PII never indexed (VI-01)
    assert dims["outlet"] == (5, False) and dims["item"] == (20, False)


def test_index_build_is_governance_only_and_never_pii(app: Any) -> None:
    with pytest.raises(AuthError):
        app.client.build_value_index(app.ceo, "pos")
    from insightflow.compile.compiler import CompileOptions, compile_dimension_values

    model = app.client._model(app.gov)
    with pytest.raises(CompileError) as e:
        compile_dimension_values(
            model, "customer_name", CompileOptions(dialect="sqlite", timezone="UTC", now=app.now)
        )
    assert e.value.code == "IF-COMPILE-NOT-INDEXABLE"


def test_bounded_refresh_reports_truncation(app: Any) -> None:
    from insightflow.api.client import InsightFlow  # noqa: F401  (keeps the import graph honest)

    built = app.client.build_value_index(app.gov, "pos", ["item"])
    assert built == {"item": (20, False)}
    app.client._loaded = app.client._loaded.__class__(
        app.client._loaded.config.model_copy(update={"valueindex": app.client._loaded.config.valueindex.model_copy(
            update={"max_values_per_column": 7})}),
        (), app.client._loaded.fingerprint, app.client._loaded.source_path)  # fmt: skip
    assert app.client.build_value_index(app.gov, "pos", ["item"]) == {"item": (7, True)}


@pytest.mark.parametrize(
    ("text", "method", "value"),
    [("Koramangala", "exact", "Koramangala"), ("koramangala", "normalized", "Koramangala"),
     ("  KORAMANGALA ", "normalized", "Koramangala"), ("Swiggy", "alias", "SWG"),
     ("Koramangla", "fuzzy", "Koramangala")],
)  # fmt: skip
def test_match_order(app: Any, text: str, method: str, value: str) -> None:
    if method == "fuzzy":
        vi(app).threshold = 0.6  # trigram similarity of this typo is ~0.67
    r = vi(app).lookup("acme", text, ["outlet", "channel"])
    assert r.status == "matched" and r.best is not None
    assert (r.best.method, r.best.value) == (method, value)


def test_partial_matches_are_never_auto_picked(app: Any) -> None:
    r = vi(app).lookup("acme", "item", ["item"])
    assert r.status == "ambiguous" and len(r.matches) == 5  # clarify with top 5 (VI-04)
    assert vi(app).lookup("acme", "Item 07", ["item"]).status == "matched"
    assert vi(app).lookup("acme", "nothing like this", ["outlet"]).status == "none"


def test_suggestions_are_filtered_by_row_scope(app: Any) -> None:
    """VI-05 / SEC2-04: a south manager never sees Mumbai outlet names in suggestions."""
    allowed = {"outlet": frozenset({1, 2})}
    assert vi(app).lookup("acme", "Bandra", ["outlet"], allowed_keys=allowed).status == "none"
    assert (
        vi(app).lookup("acme", "Koramangala", ["outlet"], allowed_keys=allowed).status == "matched"
    )
    sugg = vi(app).suggest("acme", "nagar", ["outlet"], allowed_keys=allowed, threshold=0.2)
    assert {m.value for m in sugg} <= {"Koramangala", "Indiranagar"}
    assert vi(app).lookup("globex", "Koramangala", ["outlet"]).status == "none"  # tenant scoped


def test_alias_management_is_versioned_and_audited(app: Any) -> None:
    v1 = app.client.set_value_alias(app.gov, "outlet", "Kora", "Koramangala")
    v2 = app.client.set_value_alias(app.gov, "outlet", "kora", "Indiranagar")
    assert (v1, v2) == (1, 2)
    assert vi(app).lookup("acme", "KORA", ["outlet"]).best.value == "Indiranagar"  # type: ignore[union-attr]
    events = [e for e in app.client.audit_events(app.gov) if e["action"] == "value_alias.set"]
    assert (
        events[0]["payload"]["previous"] == "Koramangala" and events[0]["payload"]["version"] == 2
    )
    with pytest.raises(ValueIndexError):
        app.client.set_value_alias(app.gov, "outlet", "x", "Not An Outlet")
    with pytest.raises(AuthError):
        app.client.set_value_alias(app.ceo, "outlet", "x", "Koramangala")


def test_scan_finds_values_inside_questions(app: Any) -> None:
    tokens = ["pichle", "mahine", "koramangala", "ki", "bikri", "swiggy", "se"]
    spans = vi(app).scan("acme", tokens, ["outlet", "channel"])
    assert [(s.text, s.lookup.best.value) for s in spans] == [
        ("koramangala", "Koramangala"),
        ("swiggy", "SWG"),
    ]  # type: ignore[union-attr]
