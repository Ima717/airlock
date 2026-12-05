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
                 "referenced_by", "not_referenced_by", "count_referencing", "references_where",
                 "changes_under", "unique_under", "duplicate_under"]
Transform = Literal["trim", "lower", "upper"]

COND_HELP = (
    "Literal value; a list for in/not_in; omitted for is_null/not_null. "
    "referenced_by / not_referenced_by: 'table.column' of a column in another table that points at this column (e.g. 'invoices.order_id'). "
    "count_referencing: {\"ref\": \"orders.customer_id\", \"where\": [conditions on those rows], \"gte\": 3} (and/or \"lte\"): "
    "how many rows of another table point at this row. "
    "references_where: {\"ref\": \"customers.id\", \"where\": [conditions]}: the row this column points at satisfies the conditions. "
    "changes_under: [\"trim\", \"lower\"]: applying these to the value would change it. "
    "unique_under: [\"trim\", \"lower\"]: no other row of this table has the same value after applying them. "
    "duplicate_under: {\"transform\": [\"trim\", \"lower\"], \"keep_first_by\": [\"created_at\", \"id\"]}: another row has the same "
    "value after the transforms and comes first in that order (this row is a later duplicate).")


class Cond(BaseModel):
    col: str = Field(description="Column name")
    op: CondOp
    value: Any = Field(default=None, description=COND_HELP)

    @model_validator(mode="after")
    def _shape(self):
        v = self.value
        if self.op in ("changes_under", "unique_under"):
            if not (isinstance(v, list) and v and all(s in ("trim", "lower", "upper") for s in v)):
                raise ValueError(f"{self.op} needs a list of transforms from trim, lower, upper")
        elif self.op == "duplicate_under":
            if not (isinstance(v, dict) and isinstance(v.get("transform"), list) and isinstance(v.get("keep_first_by"), list) and v["keep_first_by"]):
                raise ValueError("duplicate_under needs {transform: [...], keep_first_by: [columns]}")
        elif self.op in ("count_referencing", "references_where"):
            if not (isinstance(v, dict) and "." in str(v.get("ref", ""))):
                raise ValueError(f"{self.op} needs {{ref: 'table.column', where: [...]}}")
            for w in v.get("where") or []:
                Cond.model_validate(w)
            if self.op == "count_referencing" and v.get("gte") is None and v.get("lte") is None:
                raise ValueError("count_referencing needs gte and/or lte")
        return self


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

    @model_validator(mode="after")
    def _one_entry_per_table(self):
        names = [t.table for t in self.tables]
        dup = sorted({n for n in names if names.count(n) > 1})
        if dup:
            raise ValueError(f"declare each table once (repeated: {dup})")
        return self

    def for_table(self, name: str) -> TableIntent | None:
        return next((t for t in self.tables if t.table == name), None)


UUID_RX = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


NUM_RX = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?$")


def _num(v: Any) -> Decimal | None:
    """Numbers compare as numbers; text compares as numbers only when written canonically,
    so '02134' (a postcode) never equals 2134, while '247.50' equals 247.5."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float, Decimal)):
        return Decimal(str(v))
    s = str(v)
    if not NUM_RX.match(s):
        return None
    try:
        return Decimal(s)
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


def apply_transforms(v: Any, steps: list[str]) -> Any:
    if v is None:
        return None
    s = str(v)
    for step in steps:
        s = s.strip() if step == "trim" else s.lower() if step == "lower" else s.upper()
    return s


class Refs:
    """Lookups for conditions about other rows, over one state of the data (the base copy or production)."""

    def __init__(self, rows: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self._rows = rows or {}
        self._cache: dict[str, set[str]] = {}
        self._memo: dict[str, Any] = {}

    def rows(self, table: str) -> list[dict[str, Any]] | None:
        return self._rows.get(table)

    def groups(self, table: str, col: str, steps: list[str]) -> dict[Any, list[dict[str, Any]]] | None:
        k = f"g|{table}|{col}|{steps}"
        if k not in self._memo:
            rows = self.rows(table)
            if rows is None:
                return None
            g: dict[Any, list[dict[str, Any]]] = {}
            for r in rows:
                if r.get(col) is not None:
                    g.setdefault(apply_transforms(r.get(col), steps), []).append(r)
            self._memo[k] = g
        return self._memo[k]

    def counts(self, ref: str, where: list["Cond"]) -> dict[str, int] | None:
        k = f"c|{ref}|{[w.model_dump_json() for w in where]}"
        if k not in self._memo:
            table, _, col = ref.partition(".")
            rows = self.rows(table)
            if rows is None:
                return None
            c: dict[str, int] = {}
            for r in rows:
                if r.get(col) is not None and matches(where, r, self, table):
                    c[_key(r.get(col))] = c.get(_key(r.get(col)), 0) + 1
            self._memo[k] = c
        return self._memo[k]

    def lookup(self, ref: str, value: Any) -> dict[str, Any] | None:
        table, _, col = ref.partition(".")
        k = f"l|{ref}"
        if k not in self._memo:
            rows = self.rows(table)
            self._memo[k] = None if rows is None else {_key(r.get(col)): r for r in rows if r.get(col) is not None}
        idx = self._memo[k]
        return None if idx is None else idx.get(_key(value), {})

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


def _order_key(r: dict[str, Any], cols: list[str]) -> tuple:
    return tuple((r.get(c) is None, str(r.get(c))) for c in cols)


def holds(cond: Cond, row: dict[str, Any], refs: Refs | None = None, table: str | None = None) -> bool:
    """Unknown tables or missing state make a condition false: a rule is never silently true."""
    if cond.col not in row:
        return False
    v = row[cond.col]
    refs = refs or Refs()
    if cond.op == "changes_under":
        return v is not None and apply_transforms(v, cond.value) != str(v)
    if cond.op in ("unique_under", "duplicate_under"):
        steps = cond.value if cond.op == "unique_under" else cond.value["transform"]
        g = refs.groups(table or "", cond.col, steps) if table else None
        if g is None or v is None:
            return False
        same_group = g.get(apply_transforms(v, steps), [])
        others = [r for r in same_group if r is not row and r != row]
        if cond.op == "unique_under":
            return not others
        order = cond.value["keep_first_by"]
        return any(_order_key(r, order) < _order_key(row, order) for r in others)
    if cond.op == "count_referencing":
        where = [Cond.model_validate(w) for w in cond.value.get("where") or []]
        c = refs.counts(cond.value["ref"], where)
        if c is None or v is None:
            return False
        n = c.get(_key(v), 0)
        lo, hi = cond.value.get("gte"), cond.value.get("lte")
        return (lo is None or n >= int(lo)) and (hi is None or n <= int(hi))
    if cond.op == "references_where":
        target = refs.lookup(cond.value["ref"], v) if v is not None else None
        if not target:
            return False
        where = [Cond.model_validate(w) for w in cond.value.get("where") or []]
        return matches(where, target, refs, cond.value["ref"].partition(".")[0])
    if cond.op in ("referenced_by", "not_referenced_by"):
        vals = refs.values(cond.value)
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


def matches(where: list[Cond], row: dict[str, Any], refs: Refs | None = None, table: str | None = None) -> bool:
    return all(holds(c, row, refs, table) for c in where)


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
        return True, apply_transforms(old, rule.transform)
    return True, rule.to


_MISSING = object()
