"""Schema discovery: column classification and candidate joins (IF-SYS-020, VI-01)."""

from __future__ import annotations

from typing import Any

import pytest

from insightflow.catalog.connectors.base import ColumnInfo, ForeignKey, IntrospectScope, TableInfo
from insightflow.catalog.discovery import classify_column, discover, infer_relationships
from insightflow.context.runtime import OperationScope


def col(name: str, lt: str = "string", pk: bool = False) -> ColumnInfo:
    return ColumnInfo(name, 0, "TEXT", lt, True, pk)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("name", "pii"),
    [("email", "email"), ("customer_email", "email"), ("mobile", "phone"), ("phone_number", "phone"),
     ("customer_name", "person_name"), ("pan", "gov_id"), ("aadhaar_no", "gov_id"), ("dob", "dob"),
     ("ip_address", "ip"), ("outlet_name", None), ("company", None)],
)  # fmt: skip
def test_pii_classification(name: str, pii: str | None) -> None:
    assert classify_column(col(name)).pii_class == pii


def test_free_text_only_for_text_columns() -> None:
    assert classify_column(col("remarks")).free_text
    assert not classify_column(col("notes", "integer")).free_text


def test_infer_relationships_fk_and_name_match() -> None:
    outlets = TableInfo(
        None, "outlets", "table", (col("outlet_id", "integer", True),), ("outlet_id",)
    )
    stores = TableInfo(None, "stores", "table", (col("id", "integer", True),), ("id",))
    bills = TableInfo(
        None, "bills", "table",
        (col("bill_id", "integer", True), col("outlet_id", "integer"), col("store_id", "integer")),
        ("bill_id",), foreign_keys=(ForeignKey(("outlet_id",), "outlets", ("outlet_id",)),),
    )  # fmt: skip
    rels = {(r.left_table, r.right_table): r for r in infer_relationships((outlets, stores, bills))}
    fk = rels[("bills", "outlets")]
    assert (fk.cardinality, fk.source, fk.status) == ("many_to_one", "foreign_key", "unreviewed")
    nm = rels[("bills", "stores")]
    assert (nm.right_columns, nm.source) == (("id",), "name_match")


def test_fk_to_non_unique_column_is_many_to_many() -> None:
    a = TableInfo(None, "a", "table", (col("k"),), foreign_keys=(ForeignKey(("k",), "b", ("k",)),))
    b = TableInfo(None, "b", "table", (col("k"),))
    assert infer_relationships((a, b))[0].cardinality == "many_to_many"


def test_discover_fixture(conn: Any) -> None:
    snap = discover(conn, IntrospectScope(), OperationScope())
    flags = {(t.name, c.name): c.pii_class for t in snap.tables for c in t.columns if c.pii_class}
    assert flags == {("customers", "customer_name"): "person_name", ("customers", "phone"): "phone",
                     ("customers", "email"): "email"}  # fmt: skip
    pairs = {(r.left_table, r.right_table, r.cardinality) for r in snap.relationships}
    assert ("bill_items", "bills", "many_to_one") in pairs
    assert all(r.status == "unreviewed" for r in snap.relationships)
    again = discover(conn, IntrospectScope(), OperationScope())
    assert again.content_hash == snap.content_hash
