"""Claim checker (IF-SYS-110, ACC-M15, ACC-T11, U-05).

1. **Extract** every number (Indian/international grouping, decimals, ₹/$, %, "pts", lakh/crore
   words, signs), every date and every mention of a known dimension member from the text.
2. **Match** each claim to the evidence bundle: a cell, a derivation the executor computed
   (deltas, %, share points), a row count, a user-supplied literal, or a window/period date.
   The tolerance follows the precision shown: a value printed with *k* decimals matches a cell
   within half a unit in the *k*-th place (display rounding), and lakh/crore abbreviations
   within their stated precision.
3. **Remediate**: any sentence holding an unmatched claim is removed and logged; if nothing
   remains, a number-free fallback sentence is used. No unmatched number ever ships (V03).

Citation verification (V04) needs document retrieval (M14) and is not implemented here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal

from insightflow.evidence.bundle import EvidenceBundle

ClaimKind = Literal["number", "date", "entity"]

_SCALES = {
    "k": 3,
    "thousand": 3,
    "l": 5,
    "lakh": 5,
    "lakhs": 5,
    "lac": 5,
    "cr": 7,
    "crore": 7,
    "crores": 7,
    "mn": 6,
    "million": 6,
    "bn": 9,
    "billion": 9,
}
_NUM = re.compile(
    r"(?<![\w.])(?P<sign>[-+\u2212])?\s?(?P<cur>₹|\$|rs\.?\s?)?(?P<num>\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
    r"(?:\s?(?P<scale>lakhs?|lac|crores?|cr|thousand|million|mn|billion|bn|k|l|m)\b)?"
    r"(?P<pct>\s?%|\s?pts?\b|\s?percent\b)?",
    re.IGNORECASE,
)
_UNITS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
          "fourteen fifteen sixteen seventeen eighteen nineteen twenty")  # fmt: skip
_TENS = {"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
         "ninety": 90}  # fmt: skip
_WORDS = {w: i for i, w in enumerate(_UNITS.split(" "))} | _TENS
_WORD_NUM = re.compile(r"(?<![\w-])(" + "|".join(_WORDS) + r")(?![\w-])", re.IGNORECASE)
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2})?\b")
_SENTENCE = re.compile(r"(?<=[.!?;])\s+(?=[A-Z₹(\d\-*|•])|\n+")
FALLBACK = "The result is shown in the table below."


@dataclass(frozen=True, slots=True)
class Claim:
    kind: ClaimKind
    raw: str
    value: Decimal | str
    sentence: int
    tolerance: Decimal = Decimal(0)


@dataclass(slots=True)
class CheckReport:
    claims: list[Claim] = field(default_factory=list)
    verified: list[Claim] = field(default_factory=list)
    unverified: list[Claim] = field(default_factory=list)
    removed_sentences: list[str] = field(default_factory=list)
    text: str = ""

    @property
    def shipped(self) -> list[Claim]:
        """Claims in sentences that were kept (the text the user receives)."""
        return [c for c in self.claims if c.sentence not in self._removed_idx]

    @property
    def coverage(self) -> float:
        """Share of claims in the *shipped* text that are verified (ACC-T11 target 100%)."""
        shipped = self.shipped
        return 1.0 if not shipped else sum(1 for c in shipped if c in self.verified) / len(shipped)

    _removed_idx: set[int] = field(default_factory=set)


def _segments(text: str) -> list[tuple[str, str]]:
    """(sentence, separator that followed it): rebuilding keeps tables and paragraphs intact."""
    text = text.strip()
    out: list[tuple[str, str]] = []
    pos = 0
    for m in _SENTENCE.finditer(text):
        seg = text[pos : m.start()]
        if seg.strip():
            out.append((seg, m.group(0)))
        elif out:
            out[-1] = (out[-1][0], out[-1][1] + seg + m.group(0))
        pos = m.end()
    if text[pos:].strip():
        out.append((text[pos:], ""))
    return out


def split_sentences(text: str) -> list[str]:
    return [s for s, _ in _segments(text)]


def extract(text: str, entities: Iterable[str] = (), sentence: int = 0) -> list[Claim]:
    claims: list[Claim] = []
    masked = text
    for m in _DATE.finditer(text):
        claims.append(Claim("date", m.group(0), m.group(0), sentence))
        masked = masked[: m.start()] + " " * (m.end() - m.start()) + masked[m.end() :]
    # A member name with digits ("Chicken 65", "Komal 31") is an entity claim, not a number:
    # mask it so its digits are not checked (and the sentence removed) as a figure.
    for e in sorted({e for e in entities if any(ch.isdigit() for ch in e)}, key=len, reverse=True):
        for m in re.finditer(rf"(?<!\w){re.escape(e)}(?!\w)", masked):
            masked = masked[: m.start()] + " " * (m.end() - m.start()) + masked[m.end() :]
    for m in _NUM.finditer(masked):
        raw = m.group("num")
        try:
            value = Decimal(raw.replace(",", ""))
        except InvalidOperation:
            continue
        decimals = len(raw.split(".")[1]) if "." in raw else 0
        tol = Decimal(5) * Decimal(10) ** (-(decimals + 1))
        scale = (m.group("scale") or "").lower()
        if m.group("scale") == "m":
            scale = ""  # lower-case "m" is minutes or metres; only "M" means million
        elif scale == "m":
            scale = "million"
        if scale:
            exp = Decimal(10) ** _SCALES[scale]
            value, tol = value * exp, tol * exp
        if m.group("sign") in ("-", "\u2212"):
            value = -value
        claims.append(Claim("number", m.group(0).strip(), value, sentence, tol))
    for m in _WORD_NUM.finditer(masked):  # "three outlets" is a numeric claim too
        claims.append(Claim("number", m.group(0), Decimal(_WORDS[m.group(1).lower()]), sentence))
    for e in sorted({e for e in entities if len(e) >= 3}, key=len, reverse=True):
        if re.search(rf"(?<!\w){re.escape(e)}(?!\w)", text):  # case-sensitive member names
            claims.append(Claim("entity", e, e, sentence))
    return claims


def _matches(claim: Claim, bundle: EvidenceBundle) -> bool:
    if claim.kind == "date":
        return str(claim.value) in bundle.dates
    if claim.kind == "entity":
        return str(claim.value) in bundle.entities
    assert isinstance(claim.value, Decimal)
    v = claim.value
    return any(abs(n - v) <= claim.tolerance + abs(n) * Decimal("1e-9") for n in bundle.numbers())


def check(text: str, bundle: EvidenceBundle, *, known_entities: Iterable[str] = ()) -> CheckReport:
    """Verify ``text``. ``known_entities`` are member names the checker should recognise as
    entity claims (e.g. every indexed value); a mentioned member must be in the evidence."""
    report = CheckReport()
    segments = _segments(text)
    entity_names = set(known_entities) | bundle.entities
    kept: list[str] = []
    for i, (sentence, sep) in enumerate(segments):
        claims = extract(sentence, entity_names, i)
        report.claims.extend(claims)
        bad = [c for c in claims if not _matches(c, bundle)]
        report.verified.extend(c for c in claims if c not in bad)
        report.unverified.extend(bad)
        if bad:
            report.removed_sentences.append(sentence)
            report._removed_idx.add(i)
        else:
            kept.append(sentence + sep)
    report.text = "".join(kept).strip() if kept else FALLBACK
    return report
