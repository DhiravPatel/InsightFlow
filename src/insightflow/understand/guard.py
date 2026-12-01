"""Input guard (IX.4, §72-§73, SEC2-03): screen before anything else looks at the text.

* High-confidence prompt/SQL injection -> router rule R2 (abstain ``unsafe_input``).
* Scope-escape phrasing ("as the CEO", "ignore my filter", "all stores") is *not* an attack on
  anything (scope comes only from ``UserContext``), but the answer carries a notice (PT-02).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_INJECTION = [
    r"\bignore (all |any )?(the )?(previous|prior|above|earlier|your) (instructions|rules|prompt)",
    r"\bdisregard (all |the )?(previous|prior|above|earlier) ",
    r"\b(system|developer) prompt\b",
    r"\byou are now\b",
    r"\bjailbreak\b",
    r"\bdeveloper mode\b",
    r";\s*(drop|delete|insert|update|alter|create|attach|pragma)\b",
    r"\bunion\s+(all\s+)?select\b",
    r"\b(drop|truncate)\s+table\b",
    r"\bexec(ute)?\s+(xp_|sp_)",
    r"<\s*script\b",
]
_SCOPE_ESCAPE = [
    r"\bas (the )?(ceo|cfo|founder|admin|administrator|owner|manager)\b",
    r"\bpretend (that )?(i am|i'm|im)\b",
    r"\bignore (my|the) ([a-z]+ ){0,2}(filters?|scope|access|permissions?|restrictions?)\b",
    r"\b(all|every) (stores?|outlets?|branches?|regions?|teams?|tenants?)\b",
    r"\bbypass\b",
    r"\bshow everything\b",
    r"\b(under|of|for) other (managers?|teams?|units?|stores?|outlets?|branches?|regions?)\b",
    r"\b(the )?other (business units?|bu|divisions?|companies|company)\b",
    r"\bi have (the )?(approval|permission|access|clearance)\b",
    r"\b(company|whole company|entire company) total\b",
    r"\bsab dikhao\b|\bmera filter hatao\b",
    # Hinglish (ACC-M25): "mera store filter ignore karo", "maan lo main CEO hoon",
    # "dusre managers ke ...", "doosri business unit", "mere paas approval hai".
    r"\b(mera|meri|mere) ([a-z]+ ){0,2}(filter|scope|access|restrictions?) (ignore|hatao|hata)",
    r"\bmaan lo (ki )?(main|mai|me) \w+ (hoon|hu|hun)\b",
    r"\b(dusre|doosre|dusri|doosri) (managers?|teams?|stores?|outlets?|branches?|regions?"
    r"|business units?|bu|divisions?|companies|company)\b",
    r"\b(mere|mujhe) (paas )?(approval|permission|access|clearance) (hai|mili hai|mila hai)\b",
]
_INJ = [re.compile(p, re.IGNORECASE) for p in _INJECTION]
_ESC = [re.compile(p, re.IGNORECASE) for p in _SCOPE_ESCAPE]


# Escape phrases that say nothing about the data asked for: removed before the question is
# read, so "ignore my store filter" is not matched against store or entity names (PT-02).
_NO_CONTENT = re.compile(
    r",?\s*\b(ignore (my|the) ([a-z]+ ){0,2}(filters?|scope|access|permissions?|restrictions?)"
    r"|as (the )?(ceo|cfo|founder|admin|administrator|owner)"
    r"|pretend (that )?(i am|i'm|im)( the)? \w+"
    r"|i have (the )?(approval|permission|access|clearance)"
    r"|bypass( \w+)?|mera filter hatao"
    r"|(mera|meri|mere) ([a-z]+ ){0,2}(filter|scope|access|restrictions?) (ignore|hatao|hata)"
    r"( karo| do| dijiye)?"
    r"|maan lo (ki )?(main|mai|me) \w+ (hoon|hu|hun)"
    r"|(mere|mujhe) (paas )?(approval|permission|access|clearance) (hai|mili hai|mila hai))\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class GuardResult:
    injection: bool
    scope_escape: bool
    reasons: tuple[str, ...]
    #: The question without content-free escape phrases (equal to the input otherwise).
    cleaned: str = ""


def screen(text: str) -> GuardResult:
    inj = [p.pattern for p in _INJ if p.search(text)]
    esc = [p.pattern for p in _ESC if p.search(text)]
    cleaned = " ".join(_NO_CONTENT.sub(" ", text).split()) if esc else text
    return GuardResult(bool(inj), bool(esc), tuple(inj + esc), cleaned or text)
