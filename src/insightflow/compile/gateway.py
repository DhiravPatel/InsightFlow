"""SQL safety gateway (IF-SYS-036, v1 §5, IF-SYS-103-V05).

The gateway re-parses the *final SQL text* (not the builder's AST) in the target dialect and
accepts it only if:

1. it is a single statement whose root is ``SELECT`` (CTEs allowed, never recursive);
2. every AST node class is in an allow-list (no DDL/DML, PRAGMA, ATTACH, COPY, SET, INSTALL,
   LOAD, commands, LATERAL, ``SELECT INTO``...); the only window functions are the two
   ranking shapes a percentile needs (ROW_NUMBER with an ordering, COUNT(*)), without
   frames;
3. every function is allow-listed (built-ins by class, others by name per dialect);
4. every table is either a CTE defined in the statement or one of ``allowed_tables`` given
   as a plain identifier (no table functions such as ``read_csv``);
5. joins without ``ON`` only combine CTEs; subquery depth <= 2; size limits hold;
6. parameters are named, and the placeholder set equals the bound parameter names.

Approved statements are sealed (``insightflow._seal``) so connectors can refuse anything else.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from insightflow import _seal
from insightflow.catalog.connectors.base import CompiledQuery, Dialect, OutputColumn
from insightflow.errors import SafetyError

MAX_SQL_CHARS = 100_000
MAX_AST_NODES = 20_000
MAX_SUBQUERY_DEPTH = 2
MAX_JOINS = 24
MAX_CTES = 32

_ALLOWED_NODES: frozenset[type[exp.Expr]] = frozenset(
    {
        exp.Select,
        exp.From,
        exp.Join,
        exp.Table,
        exp.TableAlias,
        exp.Identifier,
        exp.Column,
        exp.Alias,
        exp.Where,
        exp.Group,
        exp.Having,
        exp.Order,
        exp.Ordered,
        exp.Limit,
        exp.With,
        exp.CTE,
        exp.Union,
        exp.Subquery,
        exp.Literal,
        exp.Boolean,
        exp.Null,
        exp.Paren,
        exp.Neg,
        exp.Add,
        exp.Sub,
        exp.Mul,
        exp.Div,
        exp.Mod,
        exp.EQ,
        exp.NEQ,
        exp.GT,
        exp.GTE,
        exp.LT,
        exp.LTE,
        exp.NullSafeEQ,
        exp.NullSafeNEQ,
        exp.And,
        exp.Or,
        exp.Not,
        exp.In,
        exp.Is,
        exp.Between,
        exp.Like,
        exp.Escape,
        exp.Case,
        exp.If,
        exp.Coalesce,
        exp.Nullif,
        exp.Abs,
        exp.Round,
        exp.Cast,
        exp.DataType,
        exp.DataTypeParam,
        exp.Sum,
        exp.Count,
        exp.Avg,
        exp.Min,
        exp.Max,
        exp.Median,
        # Percentiles (IF-SYS-034, IX.8.2): PERCENTILE_CONT(p) WITHIN GROUP (ORDER BY v), and
        # on SQLite / MySQL the ranking window shapes checked in _check_window.
        exp.PercentileCont,
        exp.WithinGroup,
        exp.Window,
        exp.RowNumber,
        exp.Floor,
        exp.Distinct,
        exp.Star,
        exp.Placeholder,
        exp.Anonymous,
        exp.Date,
        exp.TimeToStr,
        exp.TsOrDsToTimestamp,
        exp.TimestampTrunc,
        exp.TimeToUnix,
        exp.DateTrunc,
        exp.Var,
        exp.Interval,
        exp.Tuple,
        # Date arithmetic and calendar parts used by the PostgreSQL / MySQL bucket templates.
        exp.TsOrDsToDate,
        exp.DateAdd,
        exp.DateSub,
        exp.Extract,
        exp.Hour,
        exp.Month,
        exp.Year,
        exp.Day,
        exp.DayOfMonth,
        exp.DayOfWeek,
        exp.Quarter,
        exp.TimestampDiff,
        exp.Mod,
    }
)
_ANONYMOUS: dict[str, frozenset[str]] = {
    "sqlite": frozenset({"date", "datetime", "strftime", "printf", "total", "julianday", "iif"}),
    "duckdb": frozenset({"date_trunc"}),
    "postgres": frozenset({"date_trunc"}),
    "mysql": frozenset({"weekday", "makedate", "dayofmonth", "dayofweek", "timestampdiff"}),
}


def _check_window(w: exp.Window) -> None:
    """Only the two shapes a percentile needs: ROW_NUMBER() OVER (PARTITION BY ... ORDER BY v)
    and COUNT(*) OVER (PARTITION BY ...). No frames, no other window functions."""
    if (
        w.args.get("spec") is not None
        or w.args.get("alias")
        or w.args.get("over")
        not in (
            None,
            "OVER",
        )
    ):
        raise _reject("WINDOW", "window frames and named windows are not allowed")
    fn = w.this
    if isinstance(fn, exp.RowNumber) and w.args.get("order") is not None:
        return
    if isinstance(fn, exp.Count) and isinstance(fn.this, exp.Star) and w.args.get("order") is None:
        return
    raise _reject("WINDOW", f"{type(fn).__name__} is not an allowed window function")


def _check_percentile(node: exp.PercentileCont) -> None:
    # PostgreSQL form: PERCENTILE_CONT(p) WITHIN GROUP (ORDER BY v); DuckDB form:
    # QUANTILE_CONT(v, p ORDER BY v), parsed with p inside the ordering.
    p = node.this
    if not isinstance(p, exp.Literal) and isinstance(node.expression, exp.Order):
        p = node.expression.this
    try:
        ok = isinstance(p, exp.Literal) and not p.is_string and 0 < float(p.this) < 1
    except ValueError:
        ok = False
    parent = node.parent
    order_ok = isinstance(parent, exp.WithinGroup) or isinstance(node.expression, exp.Order)
    if not ok or not order_ok:
        raise _reject("FUNCTION", "PERCENTILE_CONT needs a literal fraction and an ordering")


def _reject(reason: str, detail: str) -> SafetyError:
    return SafetyError(f"{reason}: {detail}", code=f"IF-SAFETY-{reason}")


def inspect(
    sql: str, dialect: Dialect, *, allowed_tables: Iterable[str], param_names: Iterable[str]
) -> exp.Expr:
    """Validate ``sql``; returns the parsed tree or raises :class:`SafetyError`."""
    if not isinstance(sql, str) or not sql.strip():
        raise _reject("EMPTY", "no statement")
    if len(sql) > MAX_SQL_CHARS:
        raise _reject("TOO-LARGE", f"{len(sql)} characters")
    if "--" in sql or "/*" in sql:
        raise _reject("COMMENT", "comments are not allowed")
    try:
        statements = sqlglot.parse(sql, read=dialect)
    except (ParseError, TokenError):
        raise _reject("PARSE", "statement does not parse") from None
    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise _reject("MULTI-STATEMENT", f"{len(statements)} statements")
    tree = statements[0]
    if not isinstance(tree, exp.Select):
        raise _reject("NOT-SELECT", type(tree).__name__)

    cte_names: set[str] = set()
    for count, node in enumerate(tree.walk(), start=1):
        if count > MAX_AST_NODES:
            raise _reject("TOO-LARGE", "too many AST nodes")
        if type(node) not in _ALLOWED_NODES:
            raise _reject("NODE", type(node).__name__)
        if isinstance(node, exp.With):
            if node.args.get("recursive"):
                raise _reject("RECURSIVE", "recursive CTEs are not allowed")
            if len(node.expressions) > MAX_CTES:
                raise _reject("TOO-LARGE", "too many CTEs")
        if isinstance(node, exp.CTE):
            cte_names.add(node.alias_or_name.lower())
        if isinstance(node, exp.Anonymous) and node.name.lower() not in _ANONYMOUS.get(
            dialect, frozenset()
        ):
            raise _reject("FUNCTION", node.name)
        if isinstance(node, exp.Window):
            _check_window(node)
        if isinstance(node, exp.PercentileCont):
            _check_percentile(node)
        if isinstance(node, exp.Select) and node.args.get("into"):
            raise _reject("NODE", "SELECT INTO")
        if isinstance(node, exp.Placeholder) and not node.name:
            raise _reject("PARAM", "positional parameters are not allowed")

    allowed = {t.lower() for t in allowed_tables}
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            raise _reject("TABLE-FUNCTION", table.sql(dialect=dialect)[:80])
        if table.args.get("catalog"):
            raise _reject("TABLE", "catalog-qualified tables are not allowed")
        name = table.name.lower()
        qualified = f"{table.db}.{table.name}".lower() if table.db else name
        if not table.db and name in cte_names:
            continue
        if qualified not in allowed:
            raise _reject("TABLE", qualified)

    joins = list(tree.find_all(exp.Join))
    if len(joins) > MAX_JOINS:
        raise _reject("TOO-LARGE", "too many joins")
    for j in joins:
        target = j.this
        joins_cte = (
            isinstance(target, exp.Table) and not target.db and target.name.lower() in cte_names
        )
        if j.args.get("on") is None and not j.args.get("using") and not joins_cte:
            raise _reject("CROSS-JOIN", "joins without ON are only allowed between CTEs")

    for sub in tree.find_all(exp.Subquery):
        depth = sum(1 for a in _ancestors(sub) if isinstance(a, exp.Subquery)) + 1
        if depth > MAX_SUBQUERY_DEPTH:
            raise _reject("DEPTH", f"subquery depth {depth}")

    placeholders = {p.name for p in tree.find_all(exp.Placeholder)}
    names = set(param_names)
    if placeholders != names:
        raise _reject("PARAM", f"placeholders {sorted(placeholders)} != params {sorted(names)}")
    return tree


def _ancestors(node: exp.Expr) -> Iterable[exp.Expr]:
    p = node.parent
    while p is not None:
        yield p
        p = p.parent


def approve(
    *,
    dialect: Dialect,
    sql: str,
    params: Mapping[str, Any],
    allowed_tables: Iterable[str],
    output: tuple[OutputColumn, ...],
    certified: bool = False,
    warnings: tuple[str, ...] = (),
    assumptions: tuple[str, ...] = (),
    ir_node_id: str | None = None,
    compiler_version: str = "",
    window: tuple[str, str] | None = None,
) -> CompiledQuery:
    tables = tuple(sorted({t.lower() for t in allowed_tables}))
    inspect(sql, dialect, allowed_tables=tables, param_names=params.keys())
    return CompiledQuery(
        dialect=dialect,
        sql=sql,
        params=dict(params),
        output=output,
        tables=tables,
        seal=_seal.sign(dialect, sql, params.keys()),
        certified=certified,
        warnings=warnings,
        assumptions=assumptions,
        ir_node_id=ir_node_id,
        compiler_version=compiler_version,
        window=window,
    )
