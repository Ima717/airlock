"""Rule conditions over related rows, evaluated in Python over one state of the data."""
import pytest
from pydantic import ValidationError

from countersign.intent import Cond, Refs, matches, same

CUST = [
    {"id": "a", "email": "ann@x.com", "created_at": "2026-01-01"},
    {"id": "b", "email": " ANN@x.com", "created_at": "2026-02-01"},
    {"id": "c", "email": "Bo@x.com\t", "created_at": "2026-01-05"},
    {"id": "d", "email": "cy@x.com", "created_at": "2026-01-07"},
]
ORD = [{"id": f"o{i}", "customer_id": cid, "status": st} for i, (cid, st) in enumerate(
    [("a", "paid"), ("a", "shipped"), ("a", "delivered"), ("d", "paid"), ("d", "cancelled"), ("d", "pending")])]
REFS = Refs({"customers": CUST, "orders": ORD})
NORM = ["trim", "lower"]


def ids(where, table="customers"):
    rows = CUST if table == "customers" else ORD
    return [r["id"] for r in rows if matches([Cond.model_validate(w) for w in where], r, REFS, table)]


def test_changes_and_unique_under():
    assert ids([{"col": "email", "op": "changes_under", "value": NORM}]) == ["b", "c"]  # the tab counts as whitespace
    assert ids([{"col": "email", "op": "unique_under", "value": NORM}]) == ["c", "d"]


def test_duplicate_under_keeps_the_first():
    assert ids([{"col": "email", "op": "duplicate_under", "value": {"transform": NORM, "keep_first_by": ["created_at", "id"]}}]) == ["b"]


def test_count_referencing():
    loyal = {"ref": "orders.customer_id", "where": [{"col": "status", "op": "in", "value": ["paid", "shipped", "delivered"]}], "gte": 3}
    assert ids([{"col": "id", "op": "count_referencing", "value": loyal}]) == ["a"]
    assert ids([{"col": "id", "op": "count_referencing", "value": {"ref": "orders.customer_id", "lte": 0}}]) == ["b", "c"]


def test_references_where():
    w = [{"col": "customer_id", "op": "references_where", "value": {"ref": "customers.id", "where": [{"col": "email", "op": "unique_under", "value": NORM}]}}]
    assert ids(w, "orders") == ["o3", "o4", "o5"]


def test_unknown_tables_make_rules_false():
    assert not matches([Cond(col="id", op="count_referencing", value={"ref": "nope.x", "gte": 0})], CUST[0], REFS, "customers")
    assert not matches([Cond(col="email", op="unique_under", value=NORM)], CUST[0], Refs({}), "customers")


def test_rule_shapes_are_validated():
    with pytest.raises(ValidationError):
        Cond(col="email", op="changes_under", value=["shout"])
    with pytest.raises(ValidationError):
        Cond(col="id", op="count_referencing", value={"ref": "orders.customer_id"})


def test_text_is_not_compared_as_a_number_unless_canonical():
    assert not same("02134", "2134")
    assert same("247.50", 247.5)
    assert same("10", 10)
