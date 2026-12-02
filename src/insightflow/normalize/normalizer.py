"""Question normalizer (IF-SYS-101): canonicalize without changing meaning.

Pipeline: input guard -> Unicode NFKC -> Devanagari words via dictionary, else transliterated
(IF-SYS-101-V06) -> lower-case and spacing -> dictionary replacements (longest phrase first;
precedence tenant > pack > built-in, IF-SYS-101-V01) -> spelling correction **only** towards
known vocabulary with edit distance <= 2 (IF-SYS-101-V05) -> negations, numbers and time
phrases extracted. Negation words are never replaced or dropped (IF-SYS-101-V02); a
dictionary that tries to rewrite one is rejected at load time.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from insightflow.errors import InsightFlowError
from insightflow.normalize.dates import TimeContext, TimeMatch, find_times, has_future_cue
from insightflow.normalize.numbers import NumberMatch, find_numbers

MAX_QUESTION_CHARS = 1000


class InputError(InsightFlowError):
    code = "IF-INPUT-INVALID"


class LexiconError(InsightFlowError):
    code = "IF-NORM-DICTIONARY"


@dataclass(frozen=True, slots=True)
class Lexicon:
    replacements: dict[str, str]
    negations: frozenset[str]
    devanagari: dict[str, str]
    conflicts: tuple[str, ...] = ()


_DICT_KEYS = {"version", "description", "replacements", "negations", "devanagari"}


def _read(source: str | Path | dict[str, Any]) -> dict[str, Any]:
    """Load and validate one dictionary (EX-04: plain YAML, closed shape, string values)."""
    if isinstance(source, dict):
        doc: Any = source
        name = "inline dictionary"
    else:
        name = Path(source).name
        try:
            doc = yaml.safe_load(Path(source).read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise LexiconError(f"dictionary {name} cannot be read: {type(exc).__name__}") from None
    if not isinstance(doc, dict):
        raise LexiconError(f"dictionary {name} must be a mapping")
    unknown = set(doc) - _DICT_KEYS
    if unknown:
        raise LexiconError(f"dictionary {name}: unknown keys {sorted(unknown)}")
    for key in ("replacements", "devanagari"):
        m = doc.get(key) or {}
        if not isinstance(m, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and len(k) <= 80 and len(v) <= 80
            for k, v in m.items()
        ):
            raise LexiconError(f"dictionary {name}: {key} must map short strings to strings")
    negs = doc.get("negations") or []
    if not isinstance(negs, list) or not all(isinstance(n, str) for n in negs):
        raise LexiconError(f"dictionary {name}: negations must be a list of strings")
    return doc


def load_lexicon(
    packs: Sequence[str | Path | dict[str, Any]] = (),
    tenant: Sequence[str | Path | dict[str, Any]] = (),
) -> Lexicon:
    builtin = yaml.safe_load(
        resources.files("insightflow.normalize.dictionaries")
        .joinpath("builtin.yaml")
        .read_text("utf-8")
    )
    layers = (
        [("built-in", builtin)]
        + [("pack", _read(p)) for p in packs]
        + [("tenant", _read(t)) for t in tenant]
    )
    repl: dict[str, str] = {}
    origin: dict[str, str] = {}
    deva: dict[str, str] = {}
    negs: set[str] = set()
    conflicts: list[str] = []
    for layer, doc in layers:
        negs |= {str(n).lower() for n in doc.get("negations", [])}
        for k, v in (doc.get("replacements") or {}).items():
            key, val = str(k).lower().strip(), str(v).lower().strip()
            if key in repl and repl[key] != val:
                conflicts.append(
                    f"{key!r}: {origin[key]} {repl[key]!r} overridden by {layer} {val!r}"
                )
            repl[key], origin[key] = val, layer
        deva.update({str(k): str(v).lower() for k, v in (doc.get("devanagari") or {}).items()})
    for key, val in repl.items():
        if key in negs or any(n in key.split() for n in negs):
            raise LexiconError(f"dictionary may not rewrite negation {key!r} (IF-SYS-101-V02)")
        if any(n in negs for n in val.split()) and not any(n in key.split() for n in negs):
            raise LexiconError(f"dictionary may not introduce a negation via {key!r}")
    return Lexicon(repl, frozenset(negs), deva, tuple(conflicts))


# --- Devanagari transliteration (fallback for words not in the dictionary) ----------------

_CONS = dict(
    zip(
        "कखगघङचछजझञटठडढणतथदधनपफबभमयरलवशषसह",
        [
            "k",
            "kh",
            "g",
            "gh",
            "n",
            "ch",
            "chh",
            "j",
            "jh",
            "n",
            "t",
            "th",
            "d",
            "dh",
            "n",
            "t",
            "th",
            "d",
            "dh",
            "n",
            "p",
            "ph",
            "b",
            "bh",
            "m",
            "y",
            "r",
            "l",
            "v",
            "sh",
            "sh",
            "s",
            "h",
        ],
        strict=True,
    )
)
_VOWELS = {
    "अ": "a",
    "आ": "aa",
    "इ": "i",
    "ई": "ee",
    "उ": "u",
    "ऊ": "oo",
    "ए": "e",
    "ऐ": "ai",
    "ओ": "o",
    "औ": "au",
    "ऋ": "ri",
}
_MATRAS = {
    "ा": "aa",
    "ि": "i",
    "ी": "ee",
    "ु": "u",
    "ू": "oo",
    "े": "e",
    "ै": "ai",
    "ो": "o",
    "ौ": "au",
    "ृ": "ri",
    "ॉ": "o",
}
_SIGNS = {"ं": "n", "ँ": "n", "ः": "h", "़": ""}
_VIRAMA = "्"


def transliterate(word: str) -> str:
    """Simplified Devanagari -> Latin with word-final schwa deletion (matching aid only)."""
    out: list[str] = []
    i = 0
    while i < len(word):
        ch = word[i]
        if ch in _CONS:
            base = _CONS[ch]
            nxt = word[i + 1] if i + 1 < len(word) else ""
            if nxt == "़":
                i += 1
                nxt = word[i + 1] if i + 1 < len(word) else ""
            if nxt == _VIRAMA:
                out.append(base)
                i += 2
                continue
            if nxt in _MATRAS:
                out.append(base + _MATRAS[nxt])
                i += 2
                continue
            out.append(base + ("a" if i + 1 < len(word) else ""))
        elif ch in _VOWELS:
            out.append(_VOWELS[ch])
        elif ch in _MATRAS:
            out.append(_MATRAS[ch])
        elif ch in _SIGNS:
            out.append(_SIGNS[ch])
        else:
            out.append(ch)
        i += 1
    return "".join(out)


# --- spelling ------------------------------------------------------------------------------


def edit_distance(a: str, b: str, limit: int = 3) -> int:
    """Optimal string alignment distance, early exit above ``limit``."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        if min(cur) > limit:
            return limit + 1
        prev2, prev = prev, cur
    return prev[-1]


_BASE_WORDS = frozenset(
    """about above according achieve across after against all also amount amounts and
    are at aur average bahut be been before below best between bottom
    breach breached budget by calculated came can caused come compare compared comparison
    computed could count current daily data day days defined definition did display
    do does doing done drop drove during each effect estimate every expected
    explain far financial find first for forecast from fy fytd get give
    go going got growth had hai hain happen happened has have hello
    here highest hit how hua hue hui impact in increase into is
    just ka kab kahan kaise kaun kaunsa ke ki kitna kitne kitni
    ko konsa kya last least less limit list look looking lowest made
    make many maximum may me mean meaning means median mein might minimum
    mix month monthly months more most mtd much must need needs next
    number numbers of on only onto or over overall per percent percentage
    performance plan please policy previous projected qtd quarter raha rahe rahi reach
    really reason report rule rules sa sabse se see seen shall share
    should show si since so still sum summary target targets tell tha
    than thanks that the their them then there these they thi this
    those to today tomorrow top total totals track trend under until value
    values versus very violated vs wala wale wali want wants was we
    week weekly weeks went were what when where which while who whom
    whose why will wise with within without worst would wtd ya year
    yearly years yesterday ytd
    karo kariye karein karna kar dikhao dikhaiye dikha batao bataiye bata dijiye de chahiye
    """.split()  # noqa: SIM905 (last line: Hinglish request verbs are words, never values)
) | frozenset(
    w
    for line in (Path(__file__).parent / "dictionaries" / "english_common.txt")
    .read_text(encoding="utf-8")
    .splitlines()
    if not line.startswith("#")
    for w in line.split()
)


@dataclass(frozen=True, slots=True)
class Correction:
    original: str
    corrected: str
    distance: int


@dataclass(frozen=True, slots=True)
class NormalizedQuestion:
    original: str
    text: str
    script: str  # latin | devanagari | mixed
    negations: tuple[str, ...]
    numbers: tuple[NumberMatch, ...]
    times: tuple[TimeMatch, ...]
    corrections: tuple[Correction, ...] = field(default_factory=tuple)
    future: bool = False

    @property
    def tokens(self) -> list[str]:
        return self.text.split()


_TOKEN_RE = re.compile(r"₹|[\w]+(?:[.,/:-][\w]+)*|[^\s\w]", re.UNICODE)


class Normalizer:
    def __init__(
        self, lexicon: Lexicon, vocabulary: Iterable[str] = (), protected: Iterable[str] = ()
    ) -> None:
        self.lexicon = lexicon
        self._phrases = sorted(lexicon.replacements, key=lambda k: (-len(k.split()), -len(k)))
        self._repl_re = (
            re.compile(r"(?<![\w])(" + "|".join(re.escape(p) for p in self._phrases) + r")(?![\w])")
            if self._phrases
            else None
        )
        known = set(_BASE_WORDS) | set(lexicon.negations)
        # Words of indexed member names ("Summer Savers") are real words, never typos; they
        # are known but not correction targets.
        known |= {w for term in protected for w in term.lower().split() if w.isalpha()}
        for k, v in lexicon.replacements.items():
            known |= set(k.split()) | set(v.split())
        targets: set[str] = set()  # IF-SYS-101-V05: correct only towards domain vocabulary
        for term in vocabulary:
            words = set(term.lower().split())
            known |= words
            targets |= words
        # Corrections may only land on English base words or model vocabulary: never on a
        # dictionary source word (could invent a cue such as "kyun") or a negation.
        targets -= set(lexicon.negations)
        self.vocabulary = frozenset(w for w in known if w)
        self._by_len: dict[int, list[str]] = {}
        for w in targets:
            if w:
                self._by_len.setdefault(len(w), []).append(w)

    def canonical(self, term: str) -> str:
        """``term`` in the form questions take after normalization (tokens split from
        punctuation, dictionary rewrites applied, no spelling correction), so a model label
        such as "Days to close (won deals)" or a synonym such as "kitne bike" matches the
        normalized question (ACC-M01, ACC-M25)."""
        text = " ".join(_TOKEN_RE.findall(unicodedata.normalize("NFKC", term).lower()))
        if self._repl_re is not None:
            text = self._repl_re.sub(lambda m: self.lexicon.replacements[m.group(1)], text)
        return text

    def _correct(self, token: str) -> tuple[str, Correction | None]:
        if token in self.vocabulary or not token.isalpha() or len(token) < 5:
            return token, None
        if token.endswith("s") and token[:-1] in self.vocabulary:
            return token, None  # plural of a known word
        limit = 1 if len(token) <= 5 else 2
        best: list[tuple[int, str]] = []
        for n in range(len(token) - limit, len(token) + limit + 1):
            for cand in self._by_len.get(n, ()):
                d = edit_distance(token, cand, limit)
                if d <= limit:
                    best.append((d, cand))
        if not best:
            return token, None
        best.sort()
        if len(best) > 1 and best[0][0] == best[1][0]:
            return token, None  # tie: do not guess
        d, cand = best[0]
        return cand, Correction(token, cand, d)

    def normalize(self, question: str, ctx: TimeContext) -> NormalizedQuestion:
        if not isinstance(question, str) or not question.strip():
            raise InputError("question is empty", code="IF-INPUT-EMPTY")
        if len(question) > MAX_QUESTION_CHARS:
            raise InputError(
                f"question is longer than {MAX_QUESTION_CHARS} characters", code="IF-INPUT-TOO-LONG"
            )
        text = unicodedata.normalize("NFKC", question)
        text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C" or ch in "\t\n")
        has_deva = bool(re.search(r"[ऀ-ॿ]", text))
        has_latin = bool(re.search(r"[A-Za-z]", text))
        script = "mixed" if has_deva and has_latin else ("devanagari" if has_deva else "latin")
        if has_deva:
            text = re.sub(
                r"[ऀ-ॿ]+",
                lambda m: self.lexicon.devanagari.get(m.group(0)) or transliterate(m.group(0)),
                text,
            )
        text = " ".join(_TOKEN_RE.findall(text.lower()))
        if self._repl_re is not None:
            text = self._repl_re.sub(lambda m: self.lexicon.replacements[m.group(1)], text)
        corrections: list[Correction] = []
        tokens = []
        for tok in text.split():
            fixed, corr = self._correct(tok)
            tokens.append(fixed)
            if corr:
                corrections.append(corr)
        text = " ".join(tokens)
        negations = tuple(
            n
            for n in sorted(self.lexicon.negations)
            if re.search(rf"(?<![\w]){re.escape(n)}(?![\w])", text)
        )
        times = tuple(find_times(text, ctx))
        masked = list(text)
        for t in times:  # digits inside time phrases are not standalone numbers
            masked[t.start : t.end] = " " * (t.end - t.start)
        return NormalizedQuestion(
            original=question,
            text=text,
            script=script,
            negations=negations,
            numbers=tuple(find_numbers("".join(masked))),
            times=times,
            corrections=tuple(corrections),
            future=has_future_cue(text),
        )
