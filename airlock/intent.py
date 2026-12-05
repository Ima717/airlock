"""Intent contracts: what the agent says it will change, in a form code can check.

An intent says three things per table, and code checks all three against the real diff:
- scope: which rows (an AND of simple conditions, including "referenced by / not
  referenced by rows of another table"), and with `exact` that every such row is changed;
- values: for every column an update changes, its new value (a constant, or a map from
  old value to new value), or an explicit "any" the approver can see;
- bounds: operations, columns, and a row bound.
Conditions are evaluated in Python over rows, never compiled into SQL, so an intent
cannot inject anything.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

CondOp = Literal["eq", "ne", "lt", "lte", "gt", "gte", "in", "not_in", "is_null", "not_null", "like", "ilike",
                 "referenced_by", "not_referenced_by"]


class Cond(BaseModel):
    col: str = Field(description="Column name")
    op: CondOp
    value: Any = Field(default=None, description=(
        "Literal value; a list for in/not_in; omitted for is_null/not_null; for referenced_by/not_referenced_by, "
        "'table.column' naming the column in another table that points at this column (e.g. 'invoices.order_id')"))


class Assign(BaseModel):
    """The new value of one updated column: a constant (`to`), a map from old value to new value (`map`),
    or explicitly unconstrained (`any`)."""
    col: str
    to: Any = Field(default=None, description="Constant new value; used when neither map nor any is given (null means set to NULL)")
    map: dict[str, Any] | None = Field(default=None, description="Old value of this column -> new value")
    transform: list[Literal["trim", "lower", "upper"]] | None = Field(
        default=None, description="New value = old value with these applied in order (trim removes all surrounding whitespace)")
    any: bool = Field(default=False, description="True: the new value is not constrained (shown to the approver)")

    @model_validator(mode="after")
    def _one(self):
        given = (self.map is not None) + bool(self.any) + (self.transform is not None)
        if given > 1 or (given and self.to is not None):
            raise ValueError(f"set rule for {self.col}: give exactly one of to, map, transform, any")
        return self

    def kind(self) -> str:
        return "map" if self.map is not None else "transform" if self.transform is not None else "any" if self.any else "to"


class TableIntent(BaseModel):
    table: str
    operations: list[Literal["insert", "update", "delete"]] = Field(min_length=1)
    columns: list[str] = Field(default_factory=list, description="Columns an update may change")
    set: list[Assign] = Field(default_factory=list, description="For every column in `columns`: its new value rule")
    max_rows: int = Field(ge=1, le=10_000, description="Upper bound on changed rows in this table")
    where: list[Cond] = Field(default_factory=list, description="All conditions must hold for every changed row")
    exact: bool = Field(default=True, description="True: every existing row matching `where` must be updated or deleted; nothing left out")

    @model_validator(mode="after")
    def _values_declared(self):
        if "update" in self.operations:
            missing = [c for c in self.columns if c not in {a.col for a in self.set}]
            if missing:
                raise ValueError(f"{self.table}: declare a set rule (to, map or any) for updated columns {missing}")
        extra = [a.col for a in self.set if a.col not in self.columns and "insert" not in self.operations]
        if extra:
            raise ValueError(f"{self.table}: set rules for undeclared columns {extra}")
        return self

    def rule(self, col: str) -> Assign | None:
        return next((a for a in self.set if a.col == col), None)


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


class Refs:
    """Lookups for referenced_by conditions: the set of values in table.column, from a given state (base or production)."""

    def __init__(self, rows: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self._rows = rows or {}
        self._cache: dict[str, set[str]] = {}

    def values(self, ref: str) -> set[str] | None:
        if ref not in self._cache:
            table, _, col = str(ref).partition(".")
            if table not in self._rows or not col:
                return None
            self._cache[ref] = {_key(r.get(col)) for r in self._rows[table] if r.get(col) is not None}
        return self._cache[ref]


def _key(v: Any) -> str:
    s = str(v)
    return s.lower() if UUID_RX.match(s) else s


def holds(cond: Cond, row: dict[str, Any], refs: Refs | None = None) -> bool:
    if cond.col not in row:
        return False
    v = row[cond.col]
    if cond.op in ("referenced_by", "not_referenced_by"):
        vals = (refs or Refs()).values(cond.value)
        if vals is None:
            return False  # unknown reference: never silently true
        hit = v is not None and _key(v) in vals
        return hit if cond.op == "referenced_by" else not hit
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


def matches(where: list[Cond], row: dict[str, Any], refs: Refs | None = None) -> bool:
    return all(holds(c, row, refs) for c in where)


def same(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    x, y = _pair(a, b)
    return x == y


def expected(rule: Assign, old: Any) -> tuple[bool, Any]:
    """(known, value): the value the rule says this column must get, given its old value."""
    if rule.any:
        return False, None
    if rule.map is not None:
        for k, v in rule.map.items():
            if same(k, old):
                return True, v
        return True, _MISSING
    if rule.transform is not None:
        if old is None:
            return True, None
        v = str(old)
        for step in rule.transform:
            v = v.strip() if step == "trim" else v.lower() if step == "lower" else v.upper()
        return True, v
    return True, rule.to


_MISSING = object()
