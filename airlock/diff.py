"""Row-level diff between a frozen base copy and the agent's branch.

Diffing data instead of parsing the agent's SQL is the point: cascades,
defaults and triggers show up because they changed rows, whoever wrote them.
"""
from __future__ import annotations

from psycopg import Connection, sql

from .model import ChangeSet, RowChange, jsonable
from .schema_info import SchemaInfo


def _rows(conn: Connection, schema: str, table: str, pk: tuple[str, ...]) -> dict[tuple, dict]:
    rows = conn.execute(sql.SQL("select * from {}").format(sql.Identifier(schema, table))).fetchall()
    return {tuple(jsonable(r[c]) for c in pk): jsonable(dict(r)) for r in rows}


def compute(conn: Connection, info: SchemaInfo, base: str, branch: str) -> ChangeSet:
    changes: list[RowChange] = []
    for name in info.parents_first():
        t = info.tables[name]
        if not t.pk:
            raise ValueError(f"table {name} has no primary key; Airlock refuses tables it cannot key")
        before, after = _rows(conn, base, name, t.pk), _rows(conn, branch, name, t.pk)
        for key in sorted(after.keys() - before.keys()):
            changes.append(RowChange(table=name, op="insert", pk=dict(zip(t.pk, key)), new=after[key]))
        for key in sorted(before.keys() & after.keys()):
            old, new = before[key], after[key]
            if old != new:
                cols = [c for c in t.columns if old.get(c) != new.get(c)]
                changes.append(RowChange(table=name, op="update", pk=dict(zip(t.pk, key)), old=old, new=new, changed=cols))
        for key in sorted(before.keys() - after.keys()):
            changes.append(RowChange(table=name, op="delete", pk=dict(zip(t.pk, key)), old=before[key]))
    return ChangeSet(changes=changes)


def snapshot(conn: Connection, info: SchemaInfo, schema: str) -> dict[str, list[dict]]:
    """Every row of every table in `schema`, JSON-normalised. Used for exact scope and cross-table conditions."""
    return {name: [jsonable(dict(r)) for r in conn.execute(sql.SQL("select * from {}").format(sql.Identifier(schema, name))).fetchall()]
            for name in info.tables}
