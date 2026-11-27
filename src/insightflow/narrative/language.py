"""Answer language (LG-03): reply in the language of the question, deterministically.

Only the connective phrases of the English templates are rewritten through fixed tables;
numbers, metric labels and member names are left exactly as composed (labels fall back to
English, never machine-translated), so claim verification is unaffected.
"""

from __future__ import annotations

import re

HINGLISH_MARKERS = frozenset(
    {
        "kitna",
        "kitni",
        "kitne",
        "ka",
        "ki",
        "ke",
        "hai",
        "hain",
        "tha",
        "thi",
        "pichle",
        "pichhle",
        "aaj",
        "kal",
        "parso",
        "mahine",
        "hafte",
        "saal",
        "dikhao",
        "batao",
        "bikri",
        "wala",
        "wale",
        "wali",
        "sabse",
        "zyada",
        "jyada",
        "kyun",
        "kyu",
        "mein",
        "raha",
        "rahi",
        "hua",
        "hui",
        "chhodke",
        "chhodkar",
        "farak",
        "kaisa",
        "kaise",
    }
)
_FRAMES: dict[str, list[tuple[str, str]]] = {
    "hinglish": [
        ("largest increase", "sabse zyada badhat"),
        ("largest decrease", "sabse zyada giravat"),
        ("No rows matched for", "Is period ke liye koi row nahi mili:"),
        (
            "This can mean no activity or no data loaded for the period.",
            "Iska matlab ho sakta hai ki activity nahi hui ya data load nahi hua.",
        ),
        ("highest", "sabse zyada"),
        ("lowest", "sabse kam"),
        ("latest", "sabse naya"),
        (" vs ", " banaam "),
        ("periods", "periods"),
        ("values hidden for privacy", "privacy ke liye values chhupayi gayi"),
    ],
    "hi": [
        ("largest increase", "सबसे ज़्यादा बढ़त"),
        ("largest decrease", "सबसे ज़्यादा गिरावट"),
        ("No rows matched for", "इस अवधि के लिए कोई डेटा नहीं मिला:"),
        (
            "This can mean no activity or no data loaded for the period.",
            "इसका मतलब हो सकता है कि गतिविधि नहीं हुई या डेटा लोड नहीं हुआ।",
        ),
        ("highest", "सबसे ज़्यादा"),
        ("lowest", "सबसे कम"),
        ("latest", "सबसे नया"),
        (" vs ", " बनाम "),
        ("values hidden for privacy", "गोपनीयता के लिए मान छिपाए गए"),
    ],
}


def detect(original: str, script: str) -> str:
    if script in ("devanagari", "mixed") and re.search(r"[ऀ-ॿ]", original):
        return "hi"
    words = set(re.findall(r"[a-z]+", original.lower()))
    return "hinglish" if len(words & HINGLISH_MARKERS) >= 2 else "en"


_BY = re.compile(r"^(?P<metric>[^()]+?) by (?P<dim>[^()]+?) \(")
_RANGE = re.compile(r"(\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?) to (\d{4}-\d{2}-\d{2}(?: \d{2}:\d{2})?)")

# Window labels produced by compile/timeres.py, longest phrases first.
_UNITS = {
    "hinglish": {"day": "din", "week": "hafte", "month": "mahine", "quarter": "quarter",
                 "year": "saal", "fiscal year": "financial year"},
    "hi": {"day": "दिन", "week": "हफ़्ते", "month": "महीने", "quarter": "तिमाही",
           "year": "साल", "fiscal year": "वित्त वर्ष"},
}  # fmt: skip
_WINDOW = {
    "hinglish": {
        "same": ", utna hi samay jitna is {u} mein",
        "to_date": "is {u} ab tak",
        "previous": "pichhle {u}",
        "current": "is {u}",
        "ago": "{n} {u} pehle",
        "range": r"\1 se \2 tak",
    },
    "hi": {
        "same": ", उतना ही समय जितना इस {u} में",
        "to_date": "इस {u} अब तक",
        "previous": "पिछले {u}",
        "current": "इस {u}",
        "ago": "{n} {u} पहले",
        "range": r"\1 से \2 तक",
    },
}


def _window_frames(text: str, language: str) -> str:
    units, w = _UNITS[language], _WINDOW[language]
    for en in sorted(units, key=len, reverse=True):
        u = units[en]
        text = text.replace(f", same elapsed time as the current {en}", w["same"].format(u=u))
        text = text.replace(f"{en}-to-date", w["to_date"].format(u=u))
        text = text.replace(f"previous {en}", w["previous"].format(u=u))
        text = text.replace(f"current {en}", w["current"].format(u=u))
        text = re.sub(rf"(\d+) {re.escape(en)}s ago", w["ago"].format(n=r"\1", u=u), text)
    return _RANGE.sub(w["range"], text)


def localize(text: str, language: str) -> str:
    if language in ("hinglish", "hi"):
        joiner = " ke hisaab se " if language == "hinglish" else " के हिसाब से "
        text = _BY.sub(lambda m: f"{m['dim']}{joiner}{m['metric']} (", text, count=1)
        text = _window_frames(text, language)
    for src, dst in _FRAMES.get(language, ()):
        text = text.replace(src, dst)
    return text
