"""Plain data types shared by the pipeline. JSON-safe by construction."""
from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel

Op = Literal["insert", "update", "delete"]


def jsonable(v: Any) -> Any:
    if isinstance(v, (uuid.UUID,)):
        return str(v)
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, dict):
        return {k: jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    return v


class RowChange(BaseModel):
    table: str
    op: Op
    pk: dict[str, Any]
    old: dict[str, Any] | None = None
    new: dict[str, Any] | None = None
    changed: list[str] = []

    def target(self) -> dict[str, Any]:
        """The row the predicate is judged on: the new row for inserts, the old row otherwise."""
        return self.new if self.op == "insert" else self.old  # type: ignore[return-value]


class ChangeSet(BaseModel):
    changes: list[RowChange] = []

    def by_table(self) -> dict[str, list[RowChange]]:
        out: dict[str, list[RowChange]] = {}
        for c in self.changes:
            out.setdefault(c.table, []).append(c)
        return out

    def summary(self) -> dict[str, dict[str, int]]:
        s: dict[str, dict[str, int]] = {}
        for c in self.changes:
            s.setdefault(c.table, {"insert": 0, "update": 0, "delete": 0})[c.op] += 1
        return s
