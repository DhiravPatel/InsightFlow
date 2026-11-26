"""Licence checker over ``uv.lock`` (ZC-01, IF-SYS-115-V01).

``uv.lock`` pins every package (runtime, extras and dev group) but carries no licence data, so
licences are read from the *installed* distribution metadata in the current environment:

1. ``License-Expression`` (PEP 639, SPDX) when present;
2. else the short ``License`` field, normalised through an alias table;
3. else ``License ::`` trove classifiers (several classifiers are OR-ed: dual licensing).

A locked package that is not installed at the locked version (platform-specific forks,
optional native builds) can only pass through a reviewed entry in ``licence-overrides.toml``.
An override can never turn a *denied* metadata verdict into an allowed one.

Policy is ADR-009 in docs/DECISIONS.md.
"""

from __future__ import annotations

import enum
import importlib.metadata as im
import re
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

# --- policy -------------------------------------------------------------------------------

#: Spec ZC-01 list (MIT, BSD-2/3, Apache-2.0, ISC, MPL-2.0, PSF, Zlib, Unlicense) plus the
#: permissive variants accepted in ADR-009.
ALLOWED: frozenset[str] = frozenset(
    {
        "MIT",
        "MIT-0",
        "MIT-CMU",
        "HPND",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "0BSD",
        "Apache-2.0",
        "ISC",
        "MPL-2.0",
        "PSF-2.0",
        "Python-2.0",
        "Zlib",
        "Unlicense",
        "CC0-1.0",
        "BSL-1.0",
        "blessing",
        "LicenseRef-Public-Domain",
    }
)
#: Strong copyleft and source-available families (spec VIII.2 exclusions). Prefix match.
#: Note: "BSL-1.0" is the permissive Boost licence; the Business Source License is "BUSL".
DENIED_PREFIXES: tuple[str, ...] = (
    "GPL-",
    "AGPL-",
    "SSPL-",
    "BUSL-",
    "Elastic-",
    "CC-BY-NC",
    "Commons-Clause",
)

_ALIASES: Mapping[str, str] = {
    "mit": "MIT",
    "mit license": "MIT",
    "the mit license": "MIT",
    "mit-cmu": "MIT-CMU",
    "bsd": "BSD-3-Clause OR BSD-2-Clause",
    "bsd license": "BSD-3-Clause OR BSD-2-Clause",
    "new bsd": "BSD-3-Clause",
    "new bsd license": "BSD-3-Clause",
    "bsd-3-clause": "BSD-3-Clause",
    "3-clause bsd": "BSD-3-Clause",
    "3-clause bsd license": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "bsd-2-clause": "BSD-2-Clause",
    "2-clause bsd": "BSD-2-Clause",
    "simplified bsd": "BSD-2-Clause",
    "apache 2.0": "Apache-2.0",
    "apache-2.0": "Apache-2.0",
    "apache 2": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "isc": "ISC",
    "isc license": "ISC",
    "isc license (iscl)": "ISC",
    "mpl-2.0": "MPL-2.0",
    "mpl 2.0": "MPL-2.0",
    "mozilla public license 2.0 (mpl 2.0)": "MPL-2.0",
    "psf": "PSF-2.0",
    "psf-2.0": "PSF-2.0",
    "python software foundation license": "PSF-2.0",
    "zlib/libpng license": "Zlib",
    "the unlicense (unlicense)": "Unlicense",
    "unlicense": "Unlicense",
    "public domain": "LicenseRef-Public-Domain",
    "cc0 1.0 universal (cc0 1.0) public domain dedication": "CC0-1.0",
    "gnu general public license v2 (gplv2)": "GPL-2.0-only",
    "gnu general public license v3 (gplv3)": "GPL-3.0-only",
    "gnu general public license v2 or later (gplv2+)": "GPL-2.0-or-later",
    "gnu general public license v3 or later (gplv3+)": "GPL-3.0-or-later",
    "gnu affero general public license v3": "AGPL-3.0-only",
    "gnu affero general public license v3 or later (agplv3+)": "AGPL-3.0-or-later",
    "gnu lesser general public license v3 (lgplv3)": "LGPL-3.0-only",
    "gnu lesser general public license v2 or later (lgplv2+)": "LGPL-2.0-or-later",
    "server side public license (sspl)": "SSPL-1.0",
}


class Verdict(enum.Enum):
    ALLOWED = "allowed"
    DENIED = "denied"
    UNKNOWN = "unknown"  # needs human review; fails the gate


def classify_id(spdx_id: str) -> Verdict:
    sid = spdx_id.strip()
    if sid in ALLOWED:
        return Verdict.ALLOWED
    if sid.startswith(DENIED_PREFIXES):
        return Verdict.DENIED
    return Verdict.UNKNOWN


_TOKEN_RE = re.compile(r"\(|\)|[A-Za-z0-9.+:\-]+")


def classify_expression(expression: str) -> Verdict:
    """Three-valued evaluation of an SPDX expression (AND, OR, WITH, parentheses).

    ``A OR B`` is allowed if either branch is allowed; ``A AND B`` only if both are.
    ``X WITH exception`` is judged by ``X`` alone (an exception never weakens the check).
    Malformed expressions are UNKNOWN.
    """
    tokens: list[str] = _TOKEN_RE.findall(expression)
    if not tokens or "".join(tokens).replace(" ", "") != re.sub(r"\s+", "", expression):
        return Verdict.UNKNOWN
    pos = 0

    def peek() -> str | None:
        return tokens[pos] if pos < len(tokens) else None

    def take() -> str:
        nonlocal pos
        tok = tokens[pos]
        pos += 1
        return tok

    def atom() -> Verdict:
        tok = peek()
        if tok is None or tok in {")", "AND", "OR", "WITH"}:
            raise ValueError("unexpected token")
        if tok == "(":
            take()
            v = or_expr()
            if peek() != ")":
                raise ValueError("unbalanced parenthesis")
            take()
            return v
        v = classify_id(take())
        if peek() == "WITH":
            take()
            if peek() is None:
                raise ValueError("dangling WITH")
            take()
        return v

    def and_expr() -> Verdict:
        parts = [atom()]
        while peek() == "AND":
            take()
            parts.append(atom())
        if Verdict.DENIED in parts:
            return Verdict.DENIED
        if all(p is Verdict.ALLOWED for p in parts):
            return Verdict.ALLOWED
        return Verdict.UNKNOWN

    def or_expr() -> Verdict:
        parts = [and_expr()]
        while peek() == "OR":
            take()
            parts.append(and_expr())
        if Verdict.ALLOWED in parts:
            return Verdict.ALLOWED
        if all(p is Verdict.DENIED for p in parts):
            return Verdict.DENIED
        return Verdict.UNKNOWN

    try:
        result = or_expr()
    except (ValueError, IndexError):
        return Verdict.UNKNOWN
    return result if pos == len(tokens) else Verdict.UNKNOWN


# --- lockfile and metadata ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LockedPackage:
    name: str
    version: str


def _canon(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_lock(path: Path) -> tuple[tuple[LockedPackage, ...], str | None]:
    """Return locked third-party packages and the root project name (excluded from checks)."""
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    packages: list[LockedPackage] = []
    root: str | None = None
    for entry in data.get("package", []):
        source = entry.get("source", {})
        if "editable" in source or "virtual" in source:
            root = _canon(entry["name"])
            continue
        packages.append(LockedPackage(_canon(entry["name"]), str(entry["version"])))
    return tuple(sorted(set(packages), key=lambda p: (p.name, p.version))), root


@dataclass(frozen=True, slots=True)
class MetadataLicence:
    expression: str | None
    source: str  # "License-Expression" | "License" | "classifier" | "none"


def _from_classifiers(classifiers: Iterable[str]) -> str | None:
    ids: list[str] = []
    for c in classifiers:
        if not c.startswith("License ::"):
            continue
        leaf = c.split("::")[-1].strip().lower()
        if leaf == "osi approved":
            continue
        mapped = _ALIASES.get(leaf)
        ids.append(mapped if mapped else "LicenseRef-Unrecognised")
    unique = list(dict.fromkeys(ids))
    if len(unique) == 1:
        return unique[0]
    return " OR ".join(f"({i})" for i in unique) if unique else None


def _field(md: im.PackageMetadata, key: str) -> str | None:
    values = md.get_all(key)
    return str(values[0]) if values else None


def licence_from_metadata(dist: im.Distribution) -> MetadataLicence:
    md = dist.metadata
    expr = _field(md, "License-Expression")
    if expr:
        return MetadataLicence(expr.strip(), "License-Expression")
    text = (_field(md, "License") or "").strip()
    if text and "\n" not in text and len(text) <= 64:
        mapped = _ALIASES.get(text.lower())
        if mapped:
            return MetadataLicence(mapped, "License")
    from_cls = _from_classifiers(md.get_all("Classifier") or [])
    if from_cls:
        return MetadataLicence(from_cls, "classifier")
    if text:
        return MetadataLicence(None, "License (unparseable free text)")
    return MetadataLicence(None, "none")


@dataclass(frozen=True, slots=True)
class Override:
    name: str
    licence: str
    reason: str
    reviewed: str


def read_overrides(path: Path | None) -> dict[str, Override]:
    if path is None or not path.exists():
        return {}
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    result: dict[str, Override] = {}
    for item in data.get("override", []):
        missing = {"name", "licence", "reason", "reviewed"} - set(item)
        if missing:
            raise ValueError(f"licence override {item!r} is missing {sorted(missing)}")
        o = Override(_canon(item["name"]), item["licence"], item["reason"], str(item["reviewed"]))
        result[o.name] = o
    return result


# --- report ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PackageReport:
    name: str
    version: str
    installed_version: str | None
    licence: str | None
    source: str
    verdict: Verdict
    note: str = ""


@dataclass(frozen=True, slots=True)
class LicenceReport:
    packages: tuple[PackageReport, ...]

    @property
    def ok(self) -> bool:
        return all(p.verdict is Verdict.ALLOWED for p in self.packages)

    def failures(self) -> tuple[PackageReport, ...]:
        return tuple(p for p in self.packages if p.verdict is not Verdict.ALLOWED)


DistLookup = Callable[[str], im.Distribution | None]


def _installed(name: str) -> im.Distribution | None:
    try:
        return im.distribution(name)
    except im.PackageNotFoundError:
        return None


def check_lock(
    lock_path: Path,
    overrides_path: Path | None = None,
    lookup: DistLookup = _installed,
) -> LicenceReport:
    packages, _root = read_lock(lock_path)
    overrides = read_overrides(overrides_path)
    rows: list[PackageReport] = []
    for pkg in packages:
        dist = lookup(pkg.name)
        installed = dist.version if dist is not None else None
        meta = (
            licence_from_metadata(dist) if dist is not None and installed == pkg.version else None
        )
        meta_verdict = (
            classify_expression(meta.expression) if meta and meta.expression else Verdict.UNKNOWN
        )
        override = overrides.get(pkg.name)

        if meta is not None and meta_verdict is not Verdict.UNKNOWN:
            rows.append(
                PackageReport(
                    pkg.name, pkg.version, installed, meta.expression, meta.source, meta_verdict
                )
            )
            continue
        if override is not None:
            verdict = classify_expression(override.licence)
            note = f"override reviewed {override.reviewed}: {override.reason}"
            if meta is None:
                why = "not installed" if installed is None else f"installed {installed}"
                note = f"{why}; {note}"
            rows.append(
                PackageReport(
                    pkg.name, pkg.version, installed, override.licence, "override", verdict, note
                )
            )
            continue
        if meta is None:
            why = (
                "not installed in this environment"
                if installed is None
                else f"installed version {installed} differs from lock"
            )
            rows.append(
                PackageReport(
                    pkg.name,
                    pkg.version,
                    installed,
                    None,
                    "none",
                    Verdict.UNKNOWN,
                    f"{why}; install it or add a reviewed override",
                )
            )
        else:
            rows.append(
                PackageReport(
                    pkg.name,
                    pkg.version,
                    installed,
                    meta.expression,
                    meta.source,
                    Verdict.UNKNOWN,
                    "licence not recognised; needs human review",
                )
            )
    return LicenceReport(tuple(rows))


def render_text(report: LicenceReport) -> str:
    lines = [f"{'package':28} {'version':18} {'verdict':8} {'source':20} licence"]
    for p in report.packages:
        lines.append(
            f"{p.name:28} {p.version:18} {p.verdict.value:8} {p.source:20} {p.licence or '-'}"
            + (f"  # {p.note}" if p.note else "")
        )
    n_bad = len(report.failures())
    lines.append(
        f"\n{len(report.packages)} packages checked; "
        + ("all allowed." if report.ok else f"{n_bad} not allowed (see above).")
    )
    return "\n".join(lines)


def render_markdown(report: LicenceReport) -> str:
    lines = [
        "| Package | Version | Licence | Source | Verdict | Note |",
        "|---|---|---|---|---|---|",
    ]
    for p in report.packages:
        lic = (p.licence or "-").replace("|", "\\|")
        lines.append(
            f"| {p.name} | {p.version} | {lic} | {p.source} | {p.verdict.value} | {p.note} |"
        )
    return "\n".join(lines)
