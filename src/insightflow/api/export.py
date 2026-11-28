"""Answer exports (SEC2-10): rendering, watermark and spreadsheet-formula safety.

Policy lives in :meth:`insightflow.api.ask.AskService.export`. An export needs the
``can_export`` grant, which is separate from view: seeing an answer never implies being
allowed to take its rows away. The rows are re-executed under the principal's *current*
policy, capped per export, and every file carries a watermark:

* CSV: ``#`` comment lines before the header with the export id, tenant, user, time,
  request id, row count and truncation;
* JSON: a ``watermark`` object next to ``columns`` and ``rows``.

The export id and the SHA-256 of the data section are written to the audit log, so a leaked
file can be traced to the principal and export even if its header lines were stripped. Text
cells that a spreadsheet would run as a formula (leading ``=``, ``+``, ``-``, ``@``, tab or
carriage return) are prefixed with ``'`` (OWASP CSV injection guidance); numbers are written
as numbers.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

Format = Literal["csv", "json"]
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


@dataclass(frozen=True, slots=True)
class ExportResult:
    export_id: str
    media_type: str
    filename: str
    body: bytes
    rows: int
    truncated: bool
    data_sha256: str


def safe_cell(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        return "'" + value
    return value


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value


def render(
    fmt: Format,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    watermark: dict[str, Any],
) -> tuple[bytes, str]:
    """Return (file bytes, SHA-256 of the data section)."""
    if fmt == "csv":
        data = io.StringIO()
        w = csv.writer(data, lineterminator="\n")
        w.writerow([safe_cell(c) for c in columns])
        for r in rows:
            w.writerow([safe_cell(_plain(v)) for v in r])
        section = data.getvalue()
        head = "".join(f"# {k}: {str(v).replace(chr(10), ' ')}\n" for k, v in watermark.items())
        return (head + section).encode("utf-8"), hashlib.sha256(section.encode()).hexdigest()
    payload = {"columns": list(columns), "rows": [[_plain(v) for v in r] for r in rows]}
    section = json.dumps(payload, sort_keys=True, default=str)
    doc = {"watermark": watermark, **payload}
    return (
        json.dumps(doc, indent=2, sort_keys=True, default=str).encode("utf-8"),
        hashlib.sha256(section.encode()).hexdigest(),
    )
