"""Time-phrase recognition (IF-SYS-101-V04, LG-02, NF-03).

Recognizes relative phrases ("today", "last month", "pichle 7 din", "MTD", "this FY"),
explicit dates (``DD/MM/YYYY`` by default for en-IN, ISO ``YYYY-MM-DD``), ranges ("from X to
Y"), month names ("March 2026", "in march") and fiscal-year labels ("FY2025-26"). The output
is an IR range plus the original phrase for echo; resolution to concrete bounds happens later
in the principal's timezone and fiscal calendar (``insightflow.compile.timeres``).
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from insightflow.ir.nodes import AbsoluteRange, RelativeRange
from insightflow.semantic.calendar import retail_year_start
from insightflow.semantic.model import Calendar

_UNIT_WORDS = {
    "day": "day",
    "days": "day",
    "din": "day",
    "week": "week",
    "weeks": "week",
    "hafte": "week",
    "month": "month",
    "months": "month",
    "mahine": "month",
    "quarter": "quarter",
    "quarters": "quarter",
    "year": "year",
    "years": "year",
    "saal": "year",
}
_MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name} | {
    name.lower(): i for i, name in enumerate(calendar.month_abbr) if name
}
_FUTURE = re.compile(
    r"\b(hoga|hogi|honge|karenge|karega|aayega|ayega|will|tomorrow|kal\s+tak)\b"
    # Hindi future tense on common verb stems: "kharidenge", "badlegi", "chhodega" (ACC-M25).
    r"|\b(kar|ho|aa|aay|ja|jaay|de|le|kharid|bech|bik|badl|badh|ghat|gir|mil|chal|ban|ruk"
    r"|chhod|lag|dikh|pahunch|bhej|nikl|jeet|haar|sign kar)(ega|egi|enge|engi|oge|unga|ungi)\b"
)


@dataclass(frozen=True, slots=True)
class TimeMatch:
    start: int
    end: int
    phrase: str
    range: RelativeRange | AbsoluteRange
    notes: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class TimeContext:
    today: date
    fiscal_default: bool = False  # persona finance: "this year" means fiscal year (LG-02)
    fiscal_start_month: int = 4
    day_first: bool = True  # en-IN default (NF-03)
    calendar: Calendar | None = None  # NF-04: a retail calendar gives FY labels 52/53 weeks


def _rel(
    unit: str, offset: int = 0, count: int = 1, to_date: bool = False, phrase: str = ""
) -> RelativeRange:
    return RelativeRange(
        unit=unit,
        offset=offset,
        count=count,
        to_date=to_date,
        phrase=phrase[:280],
    )


_SIMPLE: list[tuple[str, tuple[str, int, bool]]] = [
    (r"day before yesterday|parso", ("day", -2, False)),
    (
        r"same quarter last year|last year'?s same quarter|same quarter of last year",
        ("quarter", -4, False),
    ),
    (r"same month last year|same month of last year", ("month", -12, False)),
    (r"month before last|the month before last|previous to last month", ("month", -2, False)),
    (r"today|aaj", ("day", 0, False)),
    # "now" for point-in-time values: today's window, read as of now (capped at now).
    (r"right now|as of now|as on date|currently|abhi(?! tak)|now", ("day", 0, False)),
    (r"yesterday|kal", ("day", -1, False)),
    (r"this week|is hafte|is week|current week", ("week", 0, False)),
    (r"last week|previous week|pichle hafte|pichhle hafte", ("week", -1, False)),
    (r"this month|is mahine|current month", ("month", 0, False)),
    (r"last month|previous month|pichle mahine|pichhle mahine", ("month", -1, False)),
    (r"this quarter|is quarter|current quarter", ("quarter", 0, False)),
    (r"last quarter|previous quarter|pichle quarter", ("quarter", -1, False)),
    (
        r"this (?:fy|financial year)|is fy|current fy|current financial year",
        ("fiscal_year", 0, False),
    ),
    (
        r"last (?:fy|financial year)|previous (?:fy|financial year)|pichle fy",
        ("fiscal_year", -1, False),
    ),
    (r"this year|is saal|current year", ("year", 0, False)),
    (r"last year|previous year|pichle saal", ("year", -1, False)),
    (r"fytd|fiscal year to date", ("fiscal_year", 0, True)),
    (r"mtd|month to date|month-to-date", ("month", 0, True)),
    (r"wtd|week to date|week-to-date", ("week", 0, True)),
    (r"qtd|quarter to date|quarter-to-date", ("quarter", 0, True)),
    (r"ytd|year to date|year-to-date", ("year", 0, True)),
]
_SIMPLE_RE = [(re.compile(rf"(?<![a-z0-9])(?:{p})(?![a-z0-9])"), v) for p, v in _SIMPLE]
_LAST_N = re.compile(
    r"(?<![a-z])(?:last|past|previous|pichle|pichhle)\s+(\d{1,4})\s+(days?|weeks?|months?|quarters?|years?|din|hafte|mahine|saal)(?![a-z])"
)
_DATE = r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})|(\d{4})-(\d{2})-(\d{2})"
_DATE_RE = re.compile(rf"(?<![\d/.-])(?:{_DATE})(?![\d/.-])")
_RANGE_RE = re.compile(
    rf"(?:from|between)\s+(?P<a>{_DATE})\s+(?:to|and|till|until|-)\s+(?P<b>{_DATE})"
)
_MONTH_RE = re.compile(
    r"(?<![a-z])(?:in\s+)?("
    + "|".join(sorted(_MONTHS, key=len, reverse=True))
    + r")(?:\s+(\d{4}))?(?![a-z])"
)
_FY_LABEL = re.compile(r"(?<![a-z0-9])fy\s?(\d{4})(?:\s?[-/]\s?(\d{2,4}))?(?![0-9])")
_QUARTER_LABEL = re.compile(r"(?<![a-z0-9])q([1-4])\s*(?:of\s+)?(\d{4})(?![0-9])")
_YEAR = re.compile(
    r"(?<![a-z0-9/.-])(?:(?:in|for|during|of|year|saal)\s+(?P<a>(?:19|20)\d{2})"
    r"|(?P<b>(?:19|20)\d{2})\s+(?:mein|me|ka|ki|ke))(?![0-9/.-])"
)


def _parse_date(text: str, ctx: TimeContext, notes: list[str]) -> date | None:
    m = re.fullmatch(_DATE, text)
    if not m:
        return None
    try:
        if m.group(4):
            return date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        d, mo = (a, b) if ctx.day_first else (b, a)
        if a <= 12 and b <= 12 and a != b:
            notes.append(f"{text} read as {'DD/MM' if ctx.day_first else 'MM/DD'} per locale")
        return date(y, mo, d)
    except ValueError:
        return None


def find_times(text: str, ctx: TimeContext) -> list[TimeMatch]:
    """All time phrases in ``text`` (lower-cased, normalized), left to right, non-overlapping."""
    found: list[TimeMatch] = []
    taken: list[tuple[int, int]] = []

    def free(a: int, b: int) -> bool:
        return all(b <= x or a >= y for x, y in taken)

    def add(
        a: int, b: int, rng: RelativeRange | AbsoluteRange, notes: list[str] | None = None
    ) -> None:
        if free(a, b):
            taken.append((a, b))
            found.append(TimeMatch(a, b, text[a:b], rng, tuple(notes or ())))

    for m in _RANGE_RE.finditer(text):
        notes: list[str] = []
        d1, d2 = _parse_date(m.group("a"), ctx, notes), _parse_date(m.group("b"), ctx, notes)
        if d1 and d2 and d1 <= d2:
            add(
                m.start(),
                m.end(),
                AbsoluteRange(start=d1, end=d2 + timedelta(days=1), phrase=m.group(0)),
                [*notes, "the end date is included"],
            )
    for m in _FY_LABEL.finditer(text):
        y = int(m.group(1))
        if ctx.calendar is not None and ctx.calendar.retail_pattern is not None:
            try:  # retail years are named after the calendar year they start in
                start = retail_year_start(y, ctx.calendar).date()
                end = retail_year_start(y + 1, ctx.calendar).date()
            except (OverflowError, ValueError):
                continue
        else:
            start = date(y, ctx.fiscal_start_month, 1)
            end = date(y + 1, ctx.fiscal_start_month, 1)
        add(m.start(), m.end(), AbsoluteRange(start=start, end=end, phrase=m.group(0)))
    for m in _LAST_N.finditer(text):
        n, unit = int(m.group(1)), _UNIT_WORDS[m.group(2)]
        add(
            m.start(),
            m.end(),
            _rel(unit, 0, n, False, m.group(0)),
            [f"'{m.group(0)}' includes the current {unit}"],
        )
    for rx, (unit, offset, to_date) in _SIMPLE_RE:
        for m in rx.finditer(text):
            phrase = m.group(0)
            notes = []
            if phrase == "kal" and _FUTURE.search(text):
                continue  # future "kal" (tomorrow) is handled as a future cue, not a range
            u = unit
            if ctx.fiscal_default and unit in ("year", "quarter") and "fy" not in phrase:
                u = "fiscal_" + unit
                notes.append(f"'{phrase}' read as the fiscal {unit} (finance persona)")
            if phrase == "parso":
                notes.append("'parso' read as the day before yesterday")
            add(m.start(), m.end(), _rel(u, offset, 1, to_date, phrase), notes)
    for m in _DATE_RE.finditer(text):
        notes = []
        d = _parse_date(m.group(0), ctx, notes)
        if d is not None:
            add(
                m.start(),
                m.end(),
                AbsoluteRange(start=d, end=d + timedelta(days=1), phrase=m.group(0)),
                notes,
            )
    for m in _MONTH_RE.finditer(text):
        name = m.group(1)
        if (
            name in ("may", "mar", "jan", "dec")
            and not m.group(2)
            and not m.group(0).startswith("in")
        ):
            continue  # common words / ambiguous abbreviations need a year or "in"
        month = _MONTHS[name]
        year = (
            int(m.group(2))
            if m.group(2)
            else (ctx.today.year if month <= ctx.today.month else ctx.today.year - 1)
        )
        start = date(year, month, 1)
        end = date(year + (month == 12), month % 12 + 1, 1)
        notes = [] if m.group(2) else [f"'{name}' read as {calendar.month_name[month]} {year}"]
        add(m.start(), m.end(), AbsoluteRange(start=start, end=end, phrase=m.group(0)), notes)
    for m in _QUARTER_LABEL.finditer(text):
        q, y = int(m.group(1)), int(m.group(2))
        start = date(y, 3 * q - 2, 1)
        end = date(y + (q == 4), (3 * q) % 12 + 1, 1)
        add(
            m.start(),
            m.end(),
            AbsoluteRange(start=start, end=end, phrase=m.group(0)),
            [f"'{m.group(0)}' read as calendar quarter {q} of {y}"],
        )
    for m in _YEAR.finditer(text):
        y = int(m.group("a") or m.group("b"))
        add(
            m.start(),
            m.end(),
            AbsoluteRange(start=date(y, 1, 1), end=date(y + 1, 1, 1), phrase=m.group(0)),
            [f"'{m.group(0)}' read as calendar year {y}"],
        )
    return sorted(found, key=lambda t: t.start)


def has_future_cue(text: str) -> bool:
    return bool(_FUTURE.search(text))
