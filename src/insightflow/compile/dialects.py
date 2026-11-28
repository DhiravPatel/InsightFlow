"""Dialect-specific SQL fragments the compiler needs, built as sqlglot ASTs.

Templates are constants parsed in the target dialect; the only variable parts are the time
column (an AST node) and the fiscal start month (an int validated by the semantic model).
"""

from __future__ import annotations

from sqlglot import exp, parse_one

from insightflow.catalog.connectors.base import Dialect
from insightflow.errors import CompileError

_SQLITE: dict[str, str] = {
    "hour": "strftime('%Y-%m-%d %H:00:00', __c)",
    "day": "date(__c)",
    "week_monday": "date(__c, '-6 days', 'weekday 1')",
    "week_sunday": "date(__c, '-6 days', 'weekday 0')",
    "month": "date(__c, 'start of month')",
    "quarter": "date(__c, 'start of month', printf('-%d months', (CAST(strftime('%m', __c) AS INTEGER) - 1) % 3))",
    "year": "date(__c, 'start of year')",
    "fiscal_quarter": "date(__c, 'start of month', printf('-%d months', (CAST(strftime('%m', __c) AS INTEGER) - {fy} + 12) % 3))",
    "fiscal_year": "date(__c, 'start of month', printf('-%d months', (CAST(strftime('%m', __c) AS INTEGER) - {fy} + 12) % 12))",
}
_DUCKDB: dict[str, str] = {
    "hour": "date_trunc('hour', __c)",
    "day": "CAST(date_trunc('day', __c) AS DATE)",
    "week_monday": "CAST(date_trunc('week', __c) AS DATE)",
    "week_sunday": "CAST(date_trunc('week', __c + INTERVAL 1 DAY) - INTERVAL 1 DAY AS DATE)",
    "month": "CAST(date_trunc('month', __c) AS DATE)",
    "quarter": "CAST(date_trunc('quarter', __c) AS DATE)",
    "year": "CAST(date_trunc('year', __c) AS DATE)",
    "fiscal_quarter": "CAST(date_trunc('quarter', __c - INTERVAL {fym1} MONTH) + INTERVAL {fym1} MONTH AS DATE)",
    "fiscal_year": "CAST(date_trunc('year', __c - INTERVAL {fym1} MONTH) + INTERVAL {fym1} MONTH AS DATE)",
}
_POSTGRES: dict[str, str] = {
    "hour": "date_trunc('hour', __c)",
    "day": "CAST(date_trunc('day', __c) AS DATE)",
    "week_monday": "CAST(date_trunc('week', __c) AS DATE)",
    "week_sunday": "CAST(date_trunc('week', __c + INTERVAL '1 day') - INTERVAL '1 day' AS DATE)",
    "month": "CAST(date_trunc('month', __c) AS DATE)",
    "quarter": "CAST(date_trunc('quarter', __c) AS DATE)",
    "year": "CAST(date_trunc('year', __c) AS DATE)",
    "fiscal_quarter": "CAST(date_trunc('quarter', __c - INTERVAL '{fym1} month') + INTERVAL '{fym1} month' AS DATE)",
    "fiscal_year": "CAST(date_trunc('year', __c - INTERVAL '{fym1} month') + INTERVAL '{fym1} month' AS DATE)",
}
#: MySQL has no date_trunc; buckets are built from DATE() and calendar parts (ADR-052).
_MYSQL_MONTH = "DATE_SUB(DATE(__c), INTERVAL (DAYOFMONTH(__c) - 1) DAY)"
_MYSQL: dict[str, str] = {
    "hour": "DATE_ADD(CAST(DATE(__c) AS DATETIME), INTERVAL HOUR(__c) HOUR)",
    "day": "DATE(__c)",
    "week_monday": "DATE_SUB(DATE(__c), INTERVAL WEEKDAY(__c) DAY)",
    "week_sunday": "DATE_SUB(DATE(__c), INTERVAL (DAYOFWEEK(__c) - 1) DAY)",
    "month": _MYSQL_MONTH,
    "quarter": f"DATE_SUB({_MYSQL_MONTH}, INTERVAL ((MONTH(__c) - 1) % 3) MONTH)",
    "year": "MAKEDATE(YEAR(__c), 1)",
    "fiscal_quarter": f"DATE_SUB({_MYSQL_MONTH}, INTERVAL ((MONTH(__c) - {{fy}} + 12) % 3) MONTH)",
    "fiscal_year": f"DATE_SUB({_MYSQL_MONTH}, INTERVAL ((MONTH(__c) - {{fy}} + 12) % 12) MONTH)",
}
_TEMPLATES: dict[str, dict[str, str]] = {
    "sqlite": _SQLITE,
    "duckdb": _DUCKDB,
    "postgres": _POSTGRES,
    "mysql": _MYSQL,
}


def bucket(
    dialect: Dialect,
    grain: str,
    column: exp.Expr,
    *,
    week_start: str,
    fiscal_start_month: int,
) -> exp.Expr:
    templates = _TEMPLATES.get(dialect)
    if templates is None:
        raise CompileError(
            f"dialect {dialect!r} is not supported yet", code="IF-COMPILE-UNSUPPORTED"
        )
    if not 1 <= fiscal_start_month <= 12:
        raise CompileError("invalid fiscal start month", code="IF-COMPILE-TIME")
    key = f"week_{week_start}" if grain == "week" else grain
    if key not in templates:
        raise CompileError(f"grain {grain!r} is not supported", code="IF-COMPILE-UNSUPPORTED")
    text = templates[key].format(fy=fiscal_start_month, fym1=fiscal_start_month - 1)
    tree = parse_one(text, read=dialect)

    def sub(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and node.name == "__c" and not node.table:
            return column.copy()
        return node

    return tree.transform(sub)


def shift_days(dialect: Dialect, column: exp.Expr, days: int) -> exp.Expr:
    """``column`` moved forward by ``days`` (validated int), so last year's rows fall into this
    year's period buckets (like-for-like comparisons)."""
    if not isinstance(days, int) or not 0 < days <= 3660:
        raise CompileError("invalid time shift", code="IF-COMPILE-TIME")
    if dialect == "sqlite":
        tree = parse_one(f"datetime(__c, '+{days} days')", read="sqlite")
    elif dialect == "duckdb":
        tree = parse_one(f"__c + INTERVAL {days} DAY", read="duckdb")
    elif dialect == "postgres":
        tree = parse_one(f"__c + INTERVAL '{days} day'", read="postgres")
    elif dialect == "mysql":
        tree = parse_one(f"DATE_ADD(__c, INTERVAL {days} DAY)", read="mysql")
    else:
        raise CompileError(
            f"dialect {dialect!r} is not supported yet", code="IF-COMPILE-UNSUPPORTED"
        )

    def sub(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and node.name == "__c" and not node.table:
            return column.copy()
        return node

    return tree.transform(sub)


_PER_DAY = {"days": 1, "hours": 24, "minutes": 1440}


def duration(dialect: Dialect, start: exp.Expr, end: exp.Expr, unit: str) -> exp.Expr:
    """``end - start`` in ``unit`` as a float (NULL when either side is NULL)."""
    k = _PER_DAY.get(unit)
    if k is None:
        raise CompileError(f"unknown duration unit {unit!r}", code="IF-COMPILE-TIME")
    if dialect == "sqlite":
        text = f"(julianday(__b) - julianday(__a)) * {k}"
    elif dialect == "duckdb":
        text = f"(epoch(CAST(__b AS TIMESTAMP)) - epoch(CAST(__a AS TIMESTAMP))) / {86400 / k}"
    elif dialect == "postgres":
        text = f"(EXTRACT(EPOCH FROM CAST(__b AS TIMESTAMP)) - EXTRACT(EPOCH FROM CAST(__a AS TIMESTAMP))) / {86400 / k}"
    elif dialect == "mysql":
        # CAST to DOUBLE first: MySQL decimal division keeps only div_precision_increment (4)
        # digits, which would round every duration.
        text = f"CAST(TIMESTAMPDIFF(MICROSECOND, __a, __b) AS DOUBLE) / {86400 / k * 1_000_000}"
    else:
        raise CompileError(
            f"dialect {dialect!r} is not supported yet", code="IF-COMPILE-UNSUPPORTED"
        )
    tree = parse_one(text, read=dialect)

    def sub(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table and node.name in ("__a", "__b"):
            return (start if node.name == "__a" else end).copy()
        return node

    return tree.transform(sub)


def float_type(dialect: Dialect) -> exp.DataType:
    name = {"sqlite": "REAL", "postgres": "DOUBLE PRECISION"}.get(dialect, "DOUBLE")
    return exp.DataType.build(name, dialect=dialect)


def period_logical_type(grain: str) -> str:
    return "timestamp" if grain == "hour" else "date"


def render(tree: exp.Expr, dialect: Dialect) -> str:
    """Final SQL text for ``dialect``. MySQL divides DECIMAL operands with only
    ``div_precision_increment`` (4) extra digits; every division is made floating-point, the
    same semantics as DuckDB (the reference) and as the ratio templates elsewhere."""
    if dialect == "mysql":

        def fp(node: exp.Expr) -> exp.Expr:
            if isinstance(node, exp.Div) and not (
                isinstance(node.this, exp.Cast) and node.this.to.is_type("double")
            ):
                return exp.Div(
                    this=exp.Cast(this=node.this, to=exp.DataType.build("DOUBLE")),
                    expression=node.expression,
                )
            return node

        tree = tree.copy().transform(fp)
    return tree.sql(dialect=dialect)
