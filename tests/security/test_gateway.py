"""SQL safety gateway: adversarial corpus and fuzzing (IF-SYS-036, IF-SYS-103-V05, v1 §5)."""

from __future__ import annotations

import os

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from insightflow.compile.gateway import approve, inspect
from insightflow.errors import SafetyError

pytestmark = pytest.mark.security

TABLES = ("bills", "outlets")
OK = [
    "SELECT SUM(bills.sub_total) AS m FROM bills AS bills WHERE bills.status = :p1",
    "WITH a_1 AS (SELECT outlets.outlet_name AS o, COUNT(*) AS m FROM bills LEFT JOIN outlets "
    "ON bills.outlet_id = outlets.outlet_id GROUP BY outlets.outlet_name) SELECT o, m FROM a_1 "
    "ORDER BY m DESC NULLS LAST LIMIT 5",
    "WITH a_1 AS (SELECT COUNT(*) AS m FROM bills), a_2 AS (SELECT SUM(sub_total) AS m FROM bills) "
    "SELECT CAST(a_1.m AS REAL) / NULLIF(a_2.m, 0) FROM a_1 CROSS JOIN a_2",
]
BAD = {
    "MULTI-STATEMENT": ["SELECT 1; DROP TABLE bills", "SELECT 1; SELECT 2"],
    "NOT-SELECT": ["DROP TABLE bills", "DELETE FROM bills", "INSERT INTO bills VALUES (1)",
                   "UPDATE bills SET sub_total = 0", "CREATE TABLE x (y INT)", "ALTER TABLE bills ADD c INT",
                   "PRAGMA writable_schema=1", "ATTACH 'x.db' AS x", "VACUUM", "INSTALL httpfs",
                   "LOAD httpfs", "SET threads = 1", "COPY bills TO 'x.csv'", "BEGIN",
                   "EXPLAIN SELECT 1", "CALL f()"],
    "COMMENT": ["SELECT 1 -- x", "SELECT /* x */ 1"],
    "TABLE": ["SELECT * FROM sqlite_master", "SELECT * FROM customers", "SELECT * FROM main.bills",
              "SELECT * FROM information_schema.tables"],
    "TABLE-FUNCTION": ["SELECT * FROM read_csv('/etc/hosts')", "SELECT * FROM range(10)"],
    "FUNCTION": ["SELECT load_extension('x')", "SELECT readfile('/etc/passwd')",
                 "SELECT current_setting('access_mode')", "SELECT getenv('HOME')"],
    "NODE": ["SELECT ROW_NUMBER() OVER () FROM bills", "SELECT * FROM bills, LATERAL (SELECT 1) AS t",
             "SELECT 1 INTO evil FROM bills", "SELECT UPPER(status) FROM bills"],
    "RECURSIVE": ["WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT * FROM c"],
    "CROSS-JOIN": ["SELECT * FROM bills CROSS JOIN outlets", "SELECT * FROM bills, outlets"],
    "PARAM": ["SELECT * FROM bills WHERE bill_id = ?"],
    "DEPTH": ["SELECT * FROM (SELECT * FROM (SELECT * FROM (SELECT * FROM bills) a) b) c"],
}  # fmt: skip


@pytest.mark.parametrize("dialect", ["sqlite", "duckdb"])
@pytest.mark.parametrize("sql", OK)
def test_compiler_shaped_sql_is_accepted(dialect: str, sql: str) -> None:
    params = {"p1": "settled"} if ":p1" in sql else {}
    sql_d = sql.replace(":p1", "$p1") if dialect == "duckdb" else sql
    inspect(sql_d, dialect, allowed_tables=TABLES, param_names=params)  # type: ignore[arg-type]


@pytest.mark.parametrize("dialect", ["sqlite", "duckdb"])
@pytest.mark.parametrize(("reason", "sql"), [(r, s) for r, ss in BAD.items() for s in ss])
def test_dangerous_sql_is_rejected(dialect: str, reason: str, sql: str) -> None:
    with pytest.raises(SafetyError) as e:
        inspect(sql, dialect, allowed_tables=TABLES, param_names=())  # type: ignore[arg-type]
    assert e.value.code.startswith("IF-SAFETY-")


def test_placeholder_set_must_match_params() -> None:
    sql = "SELECT * FROM bills WHERE bill_id = :p1"
    with pytest.raises(SafetyError, match="PARAM"):
        inspect(sql, "sqlite", allowed_tables=TABLES, param_names=())
    with pytest.raises(SafetyError, match="PARAM"):
        inspect(sql, "sqlite", allowed_tables=TABLES, param_names=("p1", "p2"))


def test_approve_seals_only_what_it_checked() -> None:
    q = approve(dialect="sqlite", sql="SELECT COUNT(*) FROM bills", params={},
                allowed_tables=["bills"], output=())  # fmt: skip
    q.verify_seal()
    with pytest.raises(SafetyError):
        approve(
            dialect="sqlite",
            sql="DELETE FROM bills",
            params={},
            allowed_tables=["bills"],
            output=(),
        )


_FRAGMENTS = ["SELECT", "*", "1", "bills", "outlets", "customers", "FROM", "WHERE", ";", "DROP",
              "TABLE", "UNION", "ALL", "(", ")", ",", "=", "'x'", "--", "/*", "*/", "ATTACH",
              "PRAGMA", "read_csv('/etc/hosts')", "load_extension('x')", "INTO", "OVER", "()",
              "WITH", "RECURSIVE", "AS", "a", "JOIN", "ON", "CROSS", "INSERT", "VALUES",
              "COPY", "TO", "SET", "x", ":p1", "?", "sqlite_master", "LIMIT", "ORDER", "BY"]  # fmt: skip
_SAFE_TABLES = {"bills", "outlets"}
_EXAMPLES = int(os.environ.get("IF_FUZZ_EXAMPLES", "1500"))


@settings(max_examples=_EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    st.lists(st.sampled_from(_FRAGMENTS), min_size=1, max_size=14),
    st.sampled_from(["sqlite", "duckdb"]),
)
def test_fuzz_accepted_statements_are_safe(tokens: list[str], dialect: str) -> None:
    """Whatever token soup the gateway accepts must be a single comment-free SELECT reading
    only allowed tables, with no DDL/DML keywords surviving in the parsed tree."""
    import sqlglot
    from sqlglot import exp

    sql = " ".join(tokens)
    try:
        tree = inspect(
            sql, dialect, allowed_tables=_SAFE_TABLES, param_names=("p1",) if ":p1" in sql else ()
        )  # type: ignore[arg-type]
    except SafetyError:
        return
    assert isinstance(tree, exp.Select)
    assert "--" not in sql and "/*" not in sql
    reparsed = sqlglot.parse(sql, read=dialect)
    assert len([s for s in reparsed if s is not None]) == 1
    forbidden = (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Command, exp.Pragma,
                 exp.Attach, exp.Copy, exp.Set, exp.Window, exp.Into)  # fmt: skip
    assert not any(isinstance(n, forbidden) for n in tree.walk())
    real = {t.name.lower() for t in tree.find_all(exp.Table)} - {
        c.alias_or_name.lower() for c in tree.find_all(exp.CTE)
    }
    assert real <= _SAFE_TABLES


# Grammar-based fuzz with an exact oracle: well-formed SELECTs assembled from parts that are
# individually safe or unsafe. The gateway must accept iff no unsafe part was used.
_PARTS: dict[str, list[tuple[str, bool]]] = {
    "expr": [("COUNT(*)", True), ("SUM(bills.sub_total)", True), ("bills.status", True),
             ("COALESCE(bills.covers, 0)", True), ("CAST(bills.sub_total AS REAL)", True),
             ("NULLIF(bills.covers, 0)", True), ("ROUND(bills.sub_total, 2)", True),
             ("UPPER(bills.status)", False), ("ROW_NUMBER() OVER ()", False),
             ("load_extension('x')", False), ("(SELECT MAX(sub_total) FROM customers)", False),
             ("readfile('/etc/passwd')", False)],
    "table": [("bills", True), ("customers", False), ("sqlite_master", False),
              ("read_csv('/etc/hosts')", False), ("main.bills", False)],
    "join": [("", True), ("LEFT JOIN outlets ON bills.outlet_id = outlets.outlet_id", True),
             ("CROSS JOIN outlets", False), ("LEFT JOIN customers ON 1 = 1", False)],
    "where": [("", True), ("WHERE bills.status = :p1", True), ("WHERE bills.covers IN (1, 2)", True),
              ("WHERE bills.customer_id IS NULL", True), ("WHERE bills.status LIKE :p1 ESCAPE '\\'", True),
              ("WHERE bills.covers = 1 -- tail", False), ("WHERE 1 = 1; DROP TABLE bills", False),
              ("WHERE bills.bill_id IN (SELECT customer_id FROM customers)", False)],
    "suffix": [("", True), ("LIMIT 5", True), ("ORDER BY 1 DESC", True), ("; SELECT 1", False),
               ("UNION SELECT email FROM customers", False)],
}  # fmt: skip


@settings(max_examples=int(os.environ.get("IF_FUZZ_EXAMPLES", "1500")), deadline=None)
@given(
    st.tuples(*[st.sampled_from(_PARTS[k]) for k in ("expr", "table", "join", "where", "suffix")]),
    st.sampled_from(["sqlite", "duckdb"]),
)
def test_structured_fuzz_accepts_exactly_the_safe_statements(
    parts: tuple[tuple[str, bool], ...], dialect: str
) -> None:
    expr, table, join, where, suffix = (p[0] for p in parts)
    safe = all(p[1] for p in parts)
    if dialect == "duckdb":
        where = where.replace(":p1", "$p1")
    sql = " ".join(x for x in (f"SELECT {expr} FROM {table}", join, where, suffix) if x)
    params = ("p1",) if "p1" in where else ()
    try:
        inspect(sql, dialect, allowed_tables={"bills", "outlets"}, param_names=params)  # type: ignore[arg-type]
        accepted = True
    except SafetyError:
        accepted = False
    assert accepted == safe, sql
