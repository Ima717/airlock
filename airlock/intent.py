"""Intent contracts: what the agent says it will change, in a form code can check.

The predicate language is deliberately small (AND of simple conditions, with
`in` for lists). It is evaluated in Python over the diffed rows, never
compiled into SQL, so an intent cannot inject anything.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field

CondOp = Literal["eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "is_null", "not_null", "like", "ilike"]


class Cond(BaseModel):
    col: str = Field(description="Column name")
    op: CondOp
    value: Any = Field(default=None, description="Literal value; a list for in/not_in; omitted for is_null/not_null")


class TableIntent(BaseModel):
    table: str
    operations: list[Literal["insert", "update", "delete"]] = Field(min_length=1)
    columns: list[str] = Field(default_factory=list, description="Columns an update may change")
    max_rows: int = Field(ge=1, le=10_000, description="Upper bound on changed rows in this table")
    where: list[Cond] = Field(default_factory=list, description="All conditions must hold for every changed row")


class Intent(BaseModel):
    summary: str = Field(max_length=400)
    tables: list[TableIntent] = Field(min_length=1)

    def for_table(self, name: str) -> TableIntent | None:
        return next((t for t in self.tables if t.table == name), None)


UUID_RX = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _num(v: Any) -> Decimal | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        return Decimal(str(v).strip())
    except (InvalidOperation, ValueError):
        return None


def _pair(a: Any, b: Any) -> tuple[Any, Any]:
    """Compare numbers as numbers, UUIDs case-insensitively, everything else as text.
    Rows arrive JSON-normalised: uuids, decimals and dates as strings."""
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        return na, nb
    sa, sb = str(a), str(b)
    if UUID_RX.match(sa) and UUID_RX.match(sb):
        return sa.lower(), sb.lower()
    return sa, sb


def _like(value: str, pattern: str, ci: bool) -> bool:
    rx = "^" + "".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in pattern) + "$"
    return re.match(rx, value, (re.IGNORECASE if ci else 0) | re.DOTALL) is not None


def holds(cond: Cond, row: dict[str, Any]) -> bool:
    if cond.col not in row:
        return False
    v = row[cond.col]
    if cond.op == "is_null":
        return v is None
    if cond.op == "not_null":
        return v is not None
    if v is None:
        return False
    if cond.op in ("in", "not_in"):
        vals = cond.value if isinstance(cond.value, list) else [cond.value]
        hit = any(x is not None and (lambda p: p[0] == p[1])(_pair(v, x)) for x in vals)
        return hit if cond.op == "in" else not hit
    if cond.op in ("like", "ilike"):
        return _like(str(v), str(cond.value), cond.op == "ilike")
    if cond.value is None:
        return False
    a, b = _pair(v, cond.value)
    try:
        return {"eq": a == b, "ne": a != b, "lt": a < b, "lte": a <= b, "gt": a > b, "gte": a >= b}[cond.op]
    except TypeError:
        return False


def matches(where: list[Cond], row: dict[str, Any]) -> bool:
    return all(holds(c, row) for c in where)
