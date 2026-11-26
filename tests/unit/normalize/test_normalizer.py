"""Normalizer (IF-SYS-101-V01..V06, LG-01/02, NF-01..03, ACC-M24)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from insightflow.normalize import (
    Normalizer,
    TimeContext,
    find_numbers,
    find_times,
    format_number,
    load_lexicon,
    parse_amount,
    transliterate,
)
from insightflow.normalize.normalizer import InputError, LexiconError

CTX = TimeContext(today=date(2026, 11, 26))
LEX = load_lexicon()
NORM = Normalizer(LEX, ["net sales", "gross sales", "outlet", "orders", "channel", "koramangala"])


@pytest.mark.parametrize(
    ("text", "value"),
    [("2 lakh", "200000"), ("2L", "200000"), ("2.5 L", "250000"), ("2,00,000", "200000"),
     ("1.2 cr", "12000000"), ("1.2 crore", "12000000"), ("50k", "50000"), ("₹5,000", "5000"),
     ("Rs. 5,000", "5000"), ("1.5 mn", "1500000"), ("3 million", "3000000"),
     ("1,234,567.89", "1234567.89"), ("12,34,567", "1234567"), ("0.05", "0.05")],
)  # fmt: skip
def test_number_formats(text: str, value: str) -> None:
    found = find_numbers(text)
    assert len(found) == 1 and found[0].value == Decimal(value)


@pytest.mark.parametrize("text", ["12,34,5678", "1,2,3", "1,23,4567", "abc"])
def test_malformed_numbers_are_not_numbers(text: str) -> None:
    assert find_numbers(text) == []


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("twenty one", 21),
        ("paanch sau", 500),
        ("do lakh", 200000),
        ("five", 5),
        ("one hundred and five", 105),
    ],
)
def test_number_words(text: str, value: int) -> None:
    assert parse_amount(text) == value


def test_do_alone_is_not_a_number() -> None:
    assert parse_amount("do it") is None


@given(st.decimals(min_value=0, max_value=10**12, places=2, allow_nan=False, allow_infinity=False),
       st.sampled_from(["en-IN", "en-US"]))  # fmt: skip
def test_formatted_numbers_parse_back_exactly(value: Decimal, locale: str) -> None:
    text = format_number(value, locale=locale)
    parsed = find_numbers(text)
    assert len(parsed) == 1 and parsed[0].value == value


def test_indian_grouping() -> None:
    assert format_number(Decimal("17257057.5")) == "1,72,57,057.5"
    assert format_number(Decimal("123")) == "123"
    assert format_number(Decimal("-100000.456"), decimals=2) == "-1,00,000.46"


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [
        ("aaj", {"unit": "day", "offset": 0}), ("today", {"unit": "day", "offset": 0}),
        ("kal ka", {"unit": "day", "offset": -1}), ("parso", {"unit": "day", "offset": -2}),
        ("is hafte", {"unit": "week", "offset": 0}), ("pichle mahine", {"unit": "month", "offset": -1}),
        ("last quarter", {"unit": "quarter", "offset": -1}), ("this fy", {"unit": "fiscal_year", "offset": 0}),
        ("mtd", {"unit": "month", "to_date": True}), ("ytd", {"unit": "year", "to_date": True}),
        ("pichle 7 din", {"unit": "day", "count": 7}), ("last 3 months", {"unit": "month", "count": 3}),
    ],
)  # fmt: skip
def test_relative_phrases(phrase: str, expected: dict[str, object]) -> None:
    t = find_times(phrase, CTX)
    assert len(t) == 1
    got = t[0].range.model_dump()
    assert all(got[k] == v for k, v in expected.items()), got


def test_absolute_dates_ranges_months_fy() -> None:
    t = find_times("from 01/03/2026 to 15/03/2026", CTX)[0]
    assert (t.range.start, t.range.end) == (date(2026, 3, 1), date(2026, 3, 16))  # type: ignore[union-attr]
    assert any("DD/MM" in n for n in t.notes)
    us = find_times("03/04/2026", TimeContext(today=date(2026, 11, 26), day_first=False))[0]
    assert us.range.start == date(2026, 3, 4)  # type: ignore[union-attr]
    assert find_times("2026-02-30", CTX) == []
    m = find_times("revenue in march", CTX)[0]
    assert (m.range.start, m.range.end) == (date(2026, 3, 1), date(2026, 4, 1))  # type: ignore[union-attr]
    dec = find_times("sales in december", CTX)[0]
    assert dec.range.start == date(2025, 12, 1)  # type: ignore[union-attr]  # most recent past
    fy = find_times("fy2025-26", CTX)[0]
    assert (fy.range.start, fy.range.end) == (date(2025, 4, 1), date(2026, 4, 1))  # type: ignore[union-attr]


def test_finance_persona_reads_years_as_fiscal() -> None:
    fin = TimeContext(today=date(2026, 11, 26), fiscal_default=True)
    assert find_times("this year", fin)[0].range.unit == "fiscal_year"  # type: ignore[union-attr]
    assert find_times("this year", CTX)[0].range.unit == "year"  # type: ignore[union-attr]


def test_future_kal_is_not_yesterday() -> None:
    q = NORM.normalize("kal kitna hoga", CTX)
    assert q.future and q.times == ()
    assert NORM.normalize("kal kitna hua", CTX).times[0].range.offset == -1  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("with_neg", "neg_word"),
    [("net sales excluding swiggy last month", "excluding"), ("orders not from zomato", "not"),
     ("bikri bina swiggy ke", "bina"), ("orders except dine in", "except"),
     ("sales without discount", "without"), ("swiggy nahi", "nahi")],
)  # fmt: skip
def test_negations_survive_normalization(with_neg: str, neg_word: str) -> None:
    """IF-SYS-101-V02 paired corpus: the negated and plain phrasing differ only by negation."""
    q = NORM.normalize(with_neg, CTX)
    assert neg_word in q.text.split() and neg_word in q.negations
    plain = NORM.normalize(with_neg.replace(neg_word, "").replace("  ", " "), CTX)
    assert plain.negations == ()


def test_dictionary_cannot_rewrite_negations() -> None:
    with pytest.raises(LexiconError):
        load_lexicon(tenant=[{"replacements": {"not": "and"}}])
    with pytest.raises(LexiconError):
        load_lexicon(tenant=[{"replacements": {"foo": "not"}}])


def test_dictionary_precedence_and_conflicts() -> None:
    lex = load_lexicon(packs=[{"replacements": {"dhanda": "sales", "kitna": "how many"}}],
                       tenant=[{"replacements": {"dhanda": "net sales"}}])  # fmt: skip
    assert lex.replacements["dhanda"] == "net sales"  # tenant > pack
    assert lex.replacements["kitna"] == "how many"  # pack > built-in
    assert any("dhanda" in c for c in lex.conflicts) and any("kitna" in c for c in lex.conflicts)


def test_spelling_corrections_only_towards_vocabulary() -> None:
    q = NORM.normalize("net slaes by outlte", CTX)
    assert q.text == "net sales by outlet"
    assert {(c.original, c.corrected) for c in q.corrections} == {
        ("slaes", "sales"),
        ("outlte", "outlet"),
    }
    assert all(c.distance <= 2 for c in q.corrections)
    # Hinglish function words are known; a typo is never corrected into a cue word.
    assert NORM.normalize("kaun sa outlet", CTX).corrections == ()
    assert NORM.normalize("xyzzyq", CTX).text == "xyzzyq"
    assert NORM.normalize("outlets", CTX).corrections == ()


def test_devanagari_and_mixed_script() -> None:
    q = NORM.normalize("आज कितनी बिक्री हुई?", CTX)
    assert q.script == "devanagari"
    assert "aaj" in q.text and "how much" in q.text and "bikri" in q.text
    assert q.times[0].range.offset == 0  # type: ignore[union-attr]
    assert NORM.normalize("आज net sales", CTX).script == "mixed"
    assert transliterate("दुकान") == "dukaan"


def test_input_guard() -> None:
    with pytest.raises(InputError) as e:
        NORM.normalize("", CTX)
    assert e.value.code == "IF-INPUT-EMPTY"
    with pytest.raises(InputError) as e:
        NORM.normalize("x" * 1001, CTX)
    assert e.value.code == "IF-INPUT-TOO-LONG"
    assert "\x00" not in NORM.normalize("net\x00 sales", CTX).text


def test_time_digits_are_not_numbers() -> None:
    q = NORM.normalize("orders from 01/03/2026 to 15/03/2026 above 2 lakh", CTX)
    assert [n.value for n in q.numbers] == [Decimal(200000)]
