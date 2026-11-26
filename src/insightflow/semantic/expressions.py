"""Owner-authored metric expressions and filters (ADR-004).

Expressions such as ``bills.sub_total - bills.discount_amount`` or ``bills.status = 'settled'``
are written and approved by a named owner, never by a model, and never travel inside IR.
They are parsed with sqlglot into an AST and accepted only if every node is in a small
allow-list: qualified columns, literals, arithmetic, comparisons, boolean logic, ``IN`` over
literals, ``IS [NOT] NULL``, ``BETWEEN``, ``CASE``, ``COALESCE``, ``NULLIF``, ``ABS``, ``ROUND``
and numeric/date ``CAST``. No subqueries, no other functions, no comments, one expression.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from insightflow.errors import SemanticModelError

MAX_EXPRESSION_CHARS = 2000

_ALLOWED: tuple[type[exp.Expr], ...] = (
    exp.Column,
    exp.Identifier,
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
    exp.Case,
    exp.If,
    exp.Coalesce,
    exp.Nullif,
    exp.Abs,
    exp.Round,
    exp.Cast,
    exp.DataType,
    exp.DataTypeParam,
    exp.Tuple,
)
_PREDICATES: tuple[type[exp.Expr], ...] = (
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
    exp.Boolean,
)
_CAST_TYPES = frozenset(
    {
        exp.DataType.Type.INT,
        exp.DataType.Type.BIGINT,
        exp.DataType.Type.SMALLINT,
        exp.DataType.Type.DECIMAL,
        exp.DataType.Type.DOUBLE,
        exp.DataType.Type.FLOAT,
        exp.DataType.Type.DATE,
        exp.DataType.Type.TIMESTAMP,
    }
)


@dataclass(frozen=True, slots=True)
class ColumnRef:
    entity: str
    column: str

    def __str__(self) -> str:
        return f"{self.entity}.{self.column}"


@dataclass(frozen=True, slots=True)
class ParsedExpression:
    text: str
    ast: exp.Expr
    columns: frozenset[ColumnRef]

    @property
    def entities(self) -> frozenset[str]:
        return frozenset(c.entity for c in self.columns)


def parse_expression(
    text: str, *, predicate: bool = False, where: str = "expression"
) -> ParsedExpression:
    """Parse and allow-list an owner expression. ``predicate=True`` requires a boolean root."""
    if not isinstance(text, str) or not text.strip():
        raise SemanticModelError(f"{where}: expression is empty", code="IF-SEM-EXPRESSION")
    if len(text) > MAX_EXPRESSION_CHARS:
        raise SemanticModelError(
            f"{where}: expression longer than {MAX_EXPRESSION_CHARS} chars",
            code="IF-SEM-EXPRESSION",
        )
    if "--" in text or "/*" in text or ";" in text:
        raise SemanticModelError(
            f"{where}: comments and ';' are not allowed", code="IF-SEM-EXPRESSION"
        )
    try:
        statements = sqlglot.parse(text, read="duckdb")
    except ParseError as exc:
        why = exc.errors[0]["description"] if exc.errors else str(exc)
        raise SemanticModelError(
            f"{where}: cannot parse {text!r}: {why}", code="IF-SEM-EXPRESSION"
        ) from None
    if len(statements) != 1 or statements[0] is None:
        raise SemanticModelError(
            f"{where}: exactly one expression is required", code="IF-SEM-EXPRESSION"
        )
    ast = statements[0]
    columns: set[ColumnRef] = set()
    for node in ast.walk():
        if not isinstance(node, _ALLOWED):
            raise SemanticModelError(
                f"{where}: {type(node).__name__} is not allowed in metric expressions "
                f"(in {text!r})",
                code="IF-SEM-EXPRESSION",
            )
        if isinstance(node, exp.Cast) and node.to.this not in _CAST_TYPES:
            raise SemanticModelError(
                f"{where}: CAST to {node.to.sql()} is not allowed", code="IF-SEM-EXPRESSION"
            )
        if isinstance(node, exp.In) and (
            node.args.get("query")
            or not all(
                isinstance(e, exp.Literal | exp.Boolean | exp.Null | exp.Neg)
                for e in node.expressions
            )
        ):
            raise SemanticModelError(
                f"{where}: IN accepts literal lists only", code="IF-SEM-EXPRESSION"
            )
        if isinstance(node, exp.Column):
            if node.args.get("db") or node.args.get("catalog") or not node.table:
                raise SemanticModelError(
                    f"{where}: column {node.sql()!r} must be written as <entity>.<column>",
                    code="IF-SEM-EXPRESSION",
                )
            columns.add(ColumnRef(node.table, node.name))
    if predicate and not isinstance(ast, _PREDICATES):
        raise SemanticModelError(
            f"{where}: filter {text!r} must be a boolean condition", code="IF-SEM-EXPRESSION"
        )
    return ParsedExpression(text, ast, frozenset(columns))


def parse_column_ref(text: str, *, where: str) -> ColumnRef:
    parts = text.split(".")
    if len(parts) != 2 or not all(p.isidentifier() for p in parts):
        raise SemanticModelError(
            f"{where}: {text!r} must be <entity>.<column>", code="IF-SEM-REFERENCE"
        )
    return ColumnRef(parts[0], parts[1])


_FORMULA_ALLOWED: tuple[type[exp.Expr], ...] = (
    exp.Column,
    exp.Identifier,
    exp.Literal,
    exp.Paren,
    exp.Neg,
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.Coalesce,
    exp.Nullif,
    exp.Abs,
    exp.Round,
)


@dataclass(frozen=True, slots=True)
class ParsedFormula:
    text: str
    ast: exp.Expr
    metrics: frozenset[str]


def parse_formula(text: str, *, where: str) -> ParsedFormula:
    """Derived-metric formula: arithmetic over *metric ids* (unqualified names)."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_EXPRESSION_CHARS:
        raise SemanticModelError(f"{where}: formula is empty or too long", code="IF-SEM-EXPRESSION")
    if "--" in text or "/*" in text or ";" in text:
        raise SemanticModelError(
            f"{where}: comments and ';' are not allowed", code="IF-SEM-EXPRESSION"
        )
    try:
        statements = sqlglot.parse(text, read="duckdb")
    except ParseError:
        raise SemanticModelError(
            f"{where}: cannot parse formula {text!r}", code="IF-SEM-EXPRESSION"
        ) from None
    if len(statements) != 1 or statements[0] is None:
        raise SemanticModelError(
            f"{where}: exactly one formula is required", code="IF-SEM-EXPRESSION"
        )
    ast = statements[0]
    metrics: set[str] = set()
    for node in ast.walk():
        if not isinstance(node, _FORMULA_ALLOWED):
            raise SemanticModelError(
                f"{where}: {type(node).__name__} is not allowed in formulas",
                code="IF-SEM-EXPRESSION",
            )
        if isinstance(node, exp.Column):
            if node.table:
                raise SemanticModelError(
                    f"{where}: formulas reference metric ids, not columns", code="IF-SEM-EXPRESSION"
                )
            metrics.add(node.name)
    return ParsedFormula(text, ast, frozenset(metrics))
