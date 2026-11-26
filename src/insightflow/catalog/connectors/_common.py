"""Shared result handling for connectors: batching, limits, type normalization."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from insightflow.catalog.connectors.base import (
    CompiledQuery,
    LogicalType,
    ResultColumn,
    ResultSet,
    estimate_bytes,
)
from insightflow.context.runtime import OperationScope

BATCH = 512


def _to_decimal(v: Any) -> Any:
    if isinstance(v, Decimal) or v is None or isinstance(v, bool):
        return v
    if isinstance(v, int | float | str):
        try:
            return Decimal(str(v))
        except InvalidOperation:
            return v
    return v


def _to_date(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, str):
        try:
            return date.fromisoformat(v[:10])
        except ValueError:
            return v
    return v


def _to_timestamp(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v)
        except ValueError:
            return v
    if isinstance(v, date) and not isinstance(v, datetime):
        return datetime(v.year, v.month, v.day)
    return v


_NORMALIZERS: dict[LogicalType, Callable[[Any], Any]] = {
    "decimal": _to_decimal,
    "date": _to_date,
    "timestamp": _to_timestamp,
}


def normalizers_for(
    query: CompiledQuery, names: Sequence[str]
) -> list[Callable[[Any], Any] | None]:
    by_name = {c.name: c.logical_type for c in query.output}
    return [_NORMALIZERS.get(by_name.get(n, "unknown")) for n in names]


def infer_type(values: Iterable[Any]) -> LogicalType:
    for v in values:
        if v is None:
            continue
        if isinstance(v, bool):
            return "boolean"
        if isinstance(v, int):
            return "integer"
        if isinstance(v, float):
            return "float"
        if isinstance(v, Decimal):
            return "decimal"
        if isinstance(v, datetime):
            return "timestamp"
        if isinstance(v, date):
            return "date"
        if isinstance(v, bytes):
            return "binary"
        return "string"
    return "unknown"


def collect(
    *,
    fetchmany: Callable[[int], list[tuple[Any, ...]]],
    names: Sequence[str],
    source_types: Sequence[str | None],
    query: CompiledQuery,
    op: OperationScope,
    source_id: str,
    started: float,
) -> ResultSet:
    """Fetch in batches until rows/bytes limits; normalize values by declared output type."""
    norms = normalizers_for(query, names)
    rows: list[tuple[Any, ...]] = []
    total = 0
    truncated_by: str | None = None
    limit = op.limits.max_rows
    while True:
        op.check()
        batch = fetchmany(BATCH)
        if not batch:
            break
        for raw in batch:
            if len(rows) >= limit:
                truncated_by = "max_rows"
                break
            size = estimate_bytes(raw)
            if total + size > op.limits.max_bytes:
                truncated_by = "max_bytes"
                break
            total += size
            rows.append(
                tuple(n(v) if n is not None else v for n, v in zip(norms, raw, strict=True))
            )
        if truncated_by:
            break
    declared = {c.name: c.logical_type for c in query.output}
    columns = tuple(
        ResultColumn(
            n,
            d
            if (d := declared.get(n)) not in (None, "unknown")
            else infer_type(r[i] for r in rows),
            source_types[i],
        )
        for i, n in enumerate(names)
    )
    return ResultSet(
        columns=columns,
        rows=tuple(rows),
        truncated=truncated_by is not None,
        truncation_reason=truncated_by,  # type: ignore[arg-type]
        elapsed_ms=round((time.monotonic() - started) * 1000, 3),
        bytes_estimate=total,
        query_fingerprint=query.fingerprint,
        source_id=source_id,
    )
