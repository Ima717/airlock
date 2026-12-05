"""Merge an approved change set into production, all or nothing.

Three-way check per row: production must still equal the base the agent
branched from, otherwise the row is a conflict and nothing is applied.
Before deleting a parent, cascade targets in production that the change set
does not account for (rows added since branching) are reported as conflicts
instead of being deleted silently.
"""
from __future__ import annotations

from typing import Any

from psycopg import Connection, sql
from pydantic import BaseModel

from .model import ChangeSet, RowChange, jsonable
from .schema_info import SchemaInfo


class Conflict(BaseModel):
    table: str
    pk: dict[str, Any]
    reason: str


class MergeResult(BaseModel):
    ok: bool
    applied: dict[str, dict[str, int]] = {}
    conflicts: list[Conflict] = []


def _where(pk: dict[str, Any]) -> tuple[sql.Composable, list[Any]]:
    parts = [sql.SQL("{} = %s").format(sql.Identifier(k)) for k in pk]
    return sql.SQL(" and ").join(parts), list(pk.values())


def _current(conn: Connection, schema: str, c: RowChange) -> dict[str, Any] | None:
    w, params = _where(c.pk)
    row = conn.execute(sql.SQL("select * from {} where {} for update").format(sql.Identifier(schema, c.table), w), params).fetchone()
    return jsonable(dict(row)) if row else None


def _orphaned_cascades(conn: Connection, info: SchemaInfo, prod: str, c: RowChange, deleting: set[tuple[str, tuple]]) -> list[Conflict]:
    out = []
    for fk in info.fks:
        if fk.parent != c.table or fk.on_delete != "cascade":
            continue
        vals = [c.pk[p] if p in c.pk else (c.old or {}).get(p) for p in fk.parent_cols]
        cond = sql.SQL(" and ").join(sql.SQL("{} = %s").format(sql.Identifier(col)) for col in fk.child_cols)
        child_pk = info.tables[fk.child].pk
        rows = conn.execute(sql.SQL("select {} from {} where {}").format(
            sql.SQL(", ").join(map(sql.Identifier, child_pk)), sql.Identifier(prod, fk.child), cond), vals).fetchall()
        for r in rows:
            key = tuple(jsonable(r[k]) for k in child_pk)
            if (fk.child, key) not in deleting:
                out.append(Conflict(table=fk.child, pk=dict(zip(child_pk, key)),
                                    reason=f"exists in production but not in the change set; deleting {c.table} would cascade to it"))
    return out


def apply(conn: Connection, info: SchemaInfo, prod: str, cs: ChangeSet) -> MergeResult:
    """Run inside the caller's transaction; raises nothing on conflicts, returns them, and the caller rolls back."""
    conn.execute("set local lock_timeout = '3s'")
    conflicts: list[Conflict] = []
    deleting = {(c.table, tuple(c.pk.values())) for c in cs.changes if c.op == "delete"}

    for c in cs.changes:
        cur = _current(conn, prod, c)
        if c.op == "insert" and cur is not None and cur != c.new:
            conflicts.append(Conflict(table=c.table, pk=c.pk, reason="a different row with this key now exists in production"))
        elif c.op in ("update", "delete"):
            if cur is None:
                conflicts.append(Conflict(table=c.table, pk=c.pk, reason="deleted in production since the branch was taken"))
            elif cur != c.old:
                diff = [k for k in cur if cur.get(k) != (c.old or {}).get(k)]
                conflicts.append(Conflict(table=c.table, pk=c.pk, reason=f"changed in production since the branch was taken ({', '.join(diff)})"))
        if c.op == "delete":
            conflicts += _orphaned_cascades(conn, info, prod, c, deleting)
    if conflicts:
        return MergeResult(ok=False, conflicts=conflicts)

    applied: dict[str, dict[str, int]] = {}
    bump = lambda t, op: applied.setdefault(t, {"insert": 0, "update": 0, "delete": 0}).__setitem__(op, applied[t][op] + 1)  # noqa: E731
    order = {t: i for i, t in enumerate(info.parents_first())}
    inserts = sorted((c for c in cs.changes if c.op == "insert"), key=lambda c: order[c.table])
    updates = [c for c in cs.changes if c.op == "update"]
    deletes = sorted((c for c in cs.changes if c.op == "delete"), key=lambda c: -order[c.table])

    for c in inserts:
        cols = list(c.new or {})
        conn.execute(sql.SQL("insert into {} ({}) values ({}) on conflict do nothing").format(
            sql.Identifier(prod, c.table), sql.SQL(", ").join(map(sql.Identifier, cols)),
            sql.SQL(", ").join(sql.Placeholder() * len(cols))), [(c.new or {})[k] for k in cols])
        bump(c.table, "insert")
    for c in updates:
        w, params = _where(c.pk)
        sets = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in c.changed)
        conn.execute(sql.SQL("update {} set {} where {}").format(sql.Identifier(prod, c.table), sets, w),
                     [(c.new or {})[k] for k in c.changed] + params)
        bump(c.table, "update")
    for c in deletes:
        w, params = _where(c.pk)
        conn.execute(sql.SQL("delete from {} where {}").format(sql.Identifier(prod, c.table), w), params)
        bump(c.table, "delete")
    return MergeResult(ok=True, applied=applied)
