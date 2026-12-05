"""ADR-064: corrections to self-contradictory spec golden cases (errata.yaml)."""

from __future__ import annotations

from typing import Any

import pytest

from insightflow.eval.corpus import Case, ErratumError, apply_errata, load_cases
from insightflow.packs import available, load_pack
from insightflow.packs.framework import lint_pack


def _raw(time: str = "as_of_now") -> dict[str, Any]:
    return {
        "id": "GC-X-0001", "domain": "x", "level": "L1", "persona": "vp", "route": "semantic",
        "accept": ["semantic"], "status": ["answered"],
        "expected": {"node": "MetricQuery", "metrics": ["arr"], "time": time},
        "phrasings": [{"language": "en", "text": "ARR yesterday"}],
    }  # fmt: skip


def _erratum(**kw: Any) -> dict[str, Any]:
    e = {"case": "GC-X-0001", "field": "time", "spec": "as_of_now", "corrected": "yesterday",
         "reason": "the phrasing says yesterday"}  # fmt: skip
    return {**e, **kw}


def test_an_erratum_corrects_the_expectation_and_is_recorded() -> None:
    (c,) = load_cases([_raw()], None, [_erratum()])
    assert c.expected["time"] == "yesterday"
    assert c.errata == ("spec erratum: time as_of_now -> yesterday (ADR-064)",)
    assert c.raw["expected"]["time"] == "as_of_now"  # the spec record itself is untouched
    (plain,) = load_cases([_raw()])
    assert plain.expected["time"] == "as_of_now" and plain.errata == ()


@pytest.mark.parametrize(
    ("erratum", "message"),
    [
        (_erratum(case="GC-X-9999"), "unknown case"),
        (_erratum(spec="month_to_date"), "expects spec value"),  # spec changed: stale
        (_erratum(reason=" "), "gives no reason"),
    ],
)
def test_a_stale_or_unexplained_erratum_fails_loudly(erratum: dict[str, Any], message: str) -> None:
    with pytest.raises(ErratumError, match=message):
        apply_errata([Case.from_yaml(_raw())], [erratum])


def test_shipped_errata_apply_and_lint_clean() -> None:
    applied = 0
    for pid in available():
        pack = load_pack(pid)
        cases = load_cases(pack.cases, pack.paraphrases(), pack.errata())
        applied += sum(1 for c in cases if c.errata)
        assert not [i for i in lint_pack(pack) if i.code == "PACK-ERRATA"]
        for e in pack.errata():
            assert len(e["reason"]) > 40  # a real reason, not a placeholder
    assert applied == 5  # GC-HRP-0044, GC-INV-0013, GC-INV-0074, GC-SAS-0014, GC-SAS-0078
