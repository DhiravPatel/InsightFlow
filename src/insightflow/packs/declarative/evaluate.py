"""SQL-semantics evaluation of semantic-model expressions over Python records.

Used by the declarative pack reference (golden metric expectations) and generator (derived
columns). Written independently of the SQL compiler: it interprets the same sqlglot AST the
semantic layer accepts (``semantic.expressions`` allow-list) with SQL rules - NULL propagates
through arithmetic and comparisons, AND/OR/NOT are three-valued, ``x / 0`` is NULL (the
compiler's NULLIF), ``IN`` with a NULL operand is unknown.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from typing import Any

import sqlglot
from sqlglot import exp

Record = Mapping[str, Any]


def _num(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, float):
        return Decimal(repr(v))
    if isinstance(v, int):
        return Decimal(v)
    return v


def _cmp_ready(a: Any, b: Any) -> tuple[Any, Any]:
    if isinstance(a, (int, float, Decimal)) and not isinstance(a, bool):
        a = _num(a)
    if isinstance(b, (int, float, Decimal)) and not isinstance(b, bool):
        b = _num(b)
    if isinstance(a, datetime) and isinstance(b, str):
        b = datetime.fromisoformat(b)
    if isinstance(b, datetime) and isinstance(a, str):
        a = datetime.fromisoformat(a)
    if isinstance(a, date) and not isinstance(a, datetime) and isinstance(b, str):
        b = date.fromisoformat(b[:10])
    if isinstance(b, date) and not isinstance(b, datetime) and isinstance(a, str):
        a = date.fromisoformat(a[:10])
    if isinstance(a, bool) and isinstance(b, Decimal):
        a = Decimal(int(a))
    if isinstance(b, bool) and isinstance(a, Decimal):
        b = Decimal(int(b))
    return a, b


@lru_cache(maxsize=4096)
def parse(text: str, predicate: bool = False) -> exp.Expr:
    del predicate
    return sqlglot.parse_one(text)


def evaluate(node: exp.Expr, rec: Record, column: Callable[[exp.Column], Any] | None = None) -> Any:
    """Value of ``node`` for ``rec`` (keys ``entity.column``, or plain names when unqualified)."""

    def col(c: exp.Column) -> Any:
        if column is not None:
            return column(c)
        key = f"{c.table}.{c.name}" if c.table else c.name
        if key not in rec:
            raise KeyError(key)
        return rec[key]

    def ev(n: exp.Expr) -> Any:
        if isinstance(n, exp.Paren):
            return ev(n.this)
        if isinstance(n, exp.Column):
            return col(n)
        if isinstance(n, exp.Literal):
            if n.is_string:
                return n.this
            try:
                return Decimal(n.this)
            except InvalidOperation:
                return n.this
        if isinstance(n, exp.Boolean):
            return bool(n.this)
        if isinstance(n, exp.Null):
            return None
        if isinstance(n, exp.Neg):
            v = _num(ev(n.this))
            return None if v is None else -v
        if isinstance(n, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
            a, b = _num(ev(n.this)), _num(ev(n.expression))
            if a is None or b is None:
                return None
            if isinstance(n, exp.Add):
                return a + b
            if isinstance(n, exp.Sub):
                return a - b
            if isinstance(n, exp.Mul):
                return a * b
            if b == 0:
                return None
            return a / b if isinstance(n, exp.Div) else a % b
        if isinstance(n, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
            a, b = ev(n.this), ev(n.expression)
            if a is None or b is None:
                return None
            a, b = _cmp_ready(a, b)
            if isinstance(n, exp.EQ):
                return bool(a == b)
            if isinstance(n, exp.NEQ):
                return bool(a != b)
            if isinstance(n, exp.GT):
                return bool(a > b)
            if isinstance(n, exp.GTE):
                return bool(a >= b)
            if isinstance(n, exp.LT):
                return bool(a < b)
            return bool(a <= b)
        if isinstance(n, exp.And):
            a, b = ev(n.this), ev(n.expression)
            if a is False or b is False:
                return False
            return None if a is None or b is None else True
        if isinstance(n, exp.Or):
            a, b = ev(n.this), ev(n.expression)
            if a is True or b is True:
                return True
            return None if a is None or b is None else False
        if isinstance(n, exp.Not):
            v = ev(n.this)
            return None if v is None else not v
        if isinstance(n, exp.In):
            v = ev(n.this)
            if v is None:
                return None
            vals = [ev(x) for x in n.expressions]
            hit = any(_cmp_ready(v, x)[0] == _cmp_ready(v, x)[1] for x in vals if x is not None)
            return True if hit else (None if any(x is None for x in vals) else False)
        if isinstance(n, exp.Is):
            v = ev(n.this)
            target = n.expression
            if isinstance(target, exp.Null):
                return v is None
            return v is bool(target.this) if isinstance(target, exp.Boolean) else v == ev(target)
        if isinstance(n, exp.Between):
            v, lo, hi = ev(n.this), ev(n.args["low"]), ev(n.args["high"])
            if v is None or lo is None or hi is None:
                return None
            v, lo = _cmp_ready(v, lo)
            v, hi = _cmp_ready(v, hi)
            return lo <= v <= hi
        if isinstance(n, exp.Case):
            for branch in n.args.get("ifs") or []:
                if ev(branch.this) is True:
                    return ev(branch.args["true"])
            d = n.args.get("default")
            return ev(d) if d is not None else None
        if isinstance(n, exp.If):
            return (
                ev(n.args["true"])
                if ev(n.this) is True
                else (ev(n.args["false"]) if n.args.get("false") is not None else None)
            )
        if isinstance(n, exp.Coalesce):
            for x in [n.this, *n.expressions]:
                v = ev(x)
                if v is not None:
                    return v
            return None
        if isinstance(n, exp.Nullif):
            a, b = ev(n.this), ev(n.expression)
            return None if a is not None and b is not None and _num(a) == _num(b) else a
        if isinstance(n, exp.Abs):
            v = _num(ev(n.this))
            return None if v is None else abs(v)
        if isinstance(n, exp.Round):
            v = _num(ev(n.this))
            d = n.args.get("decimals")
            places = int(ev(d)) if d is not None else 0
            return None if v is None else round(v, places)
        if isinstance(n, exp.Cast):
            v = ev(n.this)
            if v is None:
                return None
            to = n.to.this
            if to in (exp.DataType.Type.INT, exp.DataType.Type.BIGINT):
                return int(v)
            if to in (exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT, exp.DataType.Type.DECIMAL):
                return _num(v)
            if to == exp.DataType.Type.DATE:
                return v.date() if isinstance(v, datetime) else date.fromisoformat(str(v)[:10])
            return v
        raise ValueError(f"unsupported expression node {type(n).__name__}")

    return ev(node)


def truthy(node: exp.Expr, rec: Record) -> bool:
    """A WHERE clause keeps a row only when the predicate is TRUE (not NULL)."""
    return evaluate(node, rec) is True
