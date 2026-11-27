"""Number parsing and formatting for Indian and international styles (IF-SYS-101-V03, NF-01/02).

Accepted inputs: ``2 lakh``, ``2L``, ``2.5 L``, ``2,00,000``, ``1.2 cr``, ``1.2 crore``,
``50k``, ``₹5,000``, ``Rs. 5,000``, ``1.5 mn``, ``3 million``, ``2 billion``, ``1,234,567.89``
and small number words (``five``, ``twenty one``, ``teen``/``paanch`` in Hinglish). All values
are exact :class:`~decimal.Decimal`; nothing is converted through float.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from typing import Any

_SCALE = {
    "k": Decimal(10) ** 3,
    "thousand": Decimal(10) ** 3,
    "hazaar": Decimal(10) ** 3,
    "hazar": Decimal(10) ** 3,
    "l": Decimal(10) ** 5,
    "lac": Decimal(10) ** 5,
    "lakh": Decimal(10) ** 5,
    "lakhs": Decimal(10) ** 5,
    "lacs": Decimal(10) ** 5,
    "cr": Decimal(10) ** 7,
    "crore": Decimal(10) ** 7,
    "crores": Decimal(10) ** 7,
    "mn": Decimal(10) ** 6,
    "million": Decimal(10) ** 6,
    "millions": Decimal(10) ** 6,
    "bn": Decimal(10) ** 9,
    "billion": Decimal(10) ** 9,
}
_WORDS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
    # Hinglish (Latin-script Hindi)
    "ek": 1,
    "do": 2,
    "teen": 3,
    "char": 4,
    "chaar": 4,
    "paanch": 5,
    "panch": 5,
    "chhe": 6,
    "saat": 7,
    "aath": 8,
    "nau": 9,
    "das": 10,
    "bees": 20,
    "pachaas": 50,
    "sau": 100,
}
_AMBIGUOUS_WORDS = frozenset({"do"})  # "do" is also an English verb: only with a scale word

_NUM = r"(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?"
_SCALE_RE = "|".join(sorted(map(re.escape, _SCALE), key=len, reverse=True))
NUMBER_RE = re.compile(
    rf"(?P<cur>₹|rs\.?|inr|\$|usd)?\s*(?P<num>{_NUM})\s*(?P<scale>{_SCALE_RE})?(?![a-z0-9])",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class NumberMatch:
    start: int
    end: int
    text: str
    value: Decimal
    currency: str | None
    scaled: bool


def _valid_grouping(digits: str) -> bool:
    """Accept international (1,234,567) or Indian (12,34,567) grouping, nothing else."""
    if "," not in digits:
        return True
    parts = digits.split(",")
    if len(parts[-1]) != 3 or not (1 <= len(parts[0]) <= 3):
        return False
    middle = parts[1:-1]
    return all(len(p) == 3 for p in middle) or all(len(p) == 2 for p in middle)


_DIGIT_RUN = re.compile(r"\d[\d,]*\d|\d")


def _mask_malformed(text: str) -> str:
    """Blank out digit runs with invalid comma grouping so no fragment is read as a number."""

    def repl(m: re.Match[str]) -> str:
        run = m.group(0)
        return " " * len(run) if "," in run and not _valid_grouping(run.rstrip(",")) else run

    return _DIGIT_RUN.sub(repl, text)


def find_numbers(text: str) -> list[NumberMatch]:
    out: list[NumberMatch] = []
    for m in NUMBER_RE.finditer(_mask_malformed(text)):
        raw = m.group("num")
        integer = raw.split(".")[0]
        if not _valid_grouping(integer):
            continue
        try:
            value = Decimal(raw.replace(",", ""))
        except InvalidOperation:
            continue
        scale = m.group("scale")
        if scale:
            value *= _SCALE[scale.lower()]
        cur = m.group("cur")
        currency = None
        if cur:
            currency = "USD" if cur in ("$",) or cur.lower() == "usd" else "INR"
        if value == value.to_integral_value():
            value = value.quantize(Decimal(1))
        out.append(
            NumberMatch(m.start(), m.end(), m.group(0).strip(), value, currency, bool(scale))
        )
    return out


def parse_amount(text: str) -> Decimal | None:
    """The single number in ``text`` (digits or words), or None if absent/ambiguous."""
    found = find_numbers(text)
    if len(found) == 1 and found[0].text.strip() == text.strip():
        return found[0].value
    words = parse_number_words(text)
    if words is not None:
        return words
    return found[0].value if len(found) == 1 else None


def parse_number_words(text: str) -> Decimal | None:
    """'twenty one' -> 21, 'paanch sau' -> 500, 'do lakh' -> 200000; None if not a number."""
    tokens = re.findall(r"[a-z]+", text.lower())
    total, current, seen = Decimal(0), Decimal(0), False
    for i, t in enumerate(tokens):
        if t in _WORDS:
            if t in _AMBIGUOUS_WORDS and not (i + 1 < len(tokens) and tokens[i + 1] in _SCALE):
                return None
            if t == "sau":
                current = (current or Decimal(1)) * 100
            else:
                current += _WORDS[t]
            seen = True
        elif t == "hundred" and seen:
            current = (current or Decimal(1)) * 100
        elif t in _SCALE and seen:
            total += (current or Decimal(1)) * _SCALE[t]
            current = Decimal(0)
        elif t == "and" and seen:
            continue
        else:
            return None
    return (total + current) if seen else None


def group_indian(integer: int) -> str:
    """1234567 -> '12,34,567' (NF-01)."""
    s = str(abs(integer))
    sign = "-" if integer < 0 else ""
    if len(s) <= 3:
        return sign + s
    head, tail = s[:-3], s[-3:]
    parts: list[str] = []
    while head:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return sign + ",".join(parts) + "," + tail


def format_number(
    value: Decimal | float | int, *, locale: str = "en-IN", decimals: int | None = None
) -> str:
    """Locale-aware grouping; never rounds unless ``decimals`` is given."""
    d = value if isinstance(value, Decimal) else Decimal(str(value))
    if decimals is not None:
        d = d.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_EVEN)
    sign = "-" if d < 0 else ""
    d = abs(d)
    integer, _, frac = f"{d:f}".partition(".")
    indian = locale in ("en-IN", "hi-IN")
    grouped = group_indian(int(integer)) if indian else f"{int(integer):,}"
    return f"{sign}{grouped}" + (f".{frac}" if frac else "")


def display(value: Any, unit: str | None, currency: str | None, locale: str) -> str:
    """Display form of a value for narratives: currency symbol, locale grouping, 1-decimal
    percentages, integer counts (NF-01, CHF-01..03). Exact values stay in the data."""
    if value is None:
        return "hidden" if unit else "n/a"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int | float | Decimal):
        if unit == "currency":
            sym = {"INR": "₹", "USD": "$"}.get(currency or "", (currency or "") + " ")
            return f"{sym}{format_number(Decimal(str(value)), locale=locale, decimals=2)}"
        if unit == "percent":
            return f"{float(value):.1f}%"
        if unit == "count" or (isinstance(value, int) and unit != "ratio"):
            return format_number(Decimal(str(value)), locale=locale, decimals=0)
        return format_number(Decimal(str(value)), locale=locale, decimals=2)
    return str(value)
