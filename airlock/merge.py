"""Merge an approved change set into production, all or nothing.

Three-way check per row: production must still equal the base the agent
branched from, otherwise the row is a conflict and nothing is applied.
Before deleting a parent, cascade targets in production that the change set
does not account for (rows added since branching) are reported as conflicts
instead of being deleted silently. With an intent, the approved rule is checked again against current production:
a row that now matches an exact intent's condition but is not in the change set
(it appeared or changed after branching) is a conflict. Finally, a post-condition: production is
snapshotted inside the merge transaction, and after applying, the real
before/after diff must equal the approved change set exactly (cascades,
defaults and triggers included), or the whole merge is rolled back.
"""
from __future__ import annotations

from typing import Any

from psycopg import Connection, sql
from pydantic import BaseModel

from . import diff as diffmod
from .intent import Intent, Refs, matches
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
    postcondition: str = "not run"


def _where(pk: dict[str, Any]) -> tuple[sql.Composable, list[Any]]:
    parts = [sql.SQL("{} = %s").format(sql.Identifier(k)) for k in pk]
    return sql.SQL(" and ").join(parts), list(pk.values())


def _current(conn: Connection, schema: str, c: RowChange) -> dict[str, Any] | None:
    w, params = _where(c.pk)
    row = conn.execute(sql.SQL("select * from {} where {} for update").format(sql.Identifier(schema, c.table), w), params).fetchone()
    return jsonable(dict(row)) if row else None


def _orphaned_cascades(conn: Connection, info: SchemaInfo, prod: str, c: RowChange, accounted: set[tuple[str, tuple]]) -> list[Conflict]:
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
            if (fk.child, key) not in accounted:
                out.append(Conflict(table=fk.child, pk=dict(zip(child_pk, key)),
                                    reason=f"exists in production but not in the change set; deleting {c.table} would cascade to it"))
    return out


def _rule_conflicts(conn: Connection, info: SchemaInfo, prod: str, cs: ChangeSet, intent: Intent) -> list[Conflict]:
    """The approved rule, evaluated again on current production:
    every row the change set updates or deletes must still satisfy it (a condition on another table can flip), and
    for an exact rule, every row it now selects must be in the change set."""
    rows = diffmod.snapshot(conn, info, prod)
    refs, out = Refs(rows), []
    by_table = cs.by_table()
    for ti in intent.tables:
        if ti.table not in info.tables:
            continue
        pk = info.tables[ti.table].pk
        current = {tuple(str(r.get(k)).lower() for k in pk): r for r in rows[ti.table]}
        for c in by_table.get(ti.table, []):
            if c.op in ("update", "delete") and ti.where:
                r = current.get(tuple(str(c.pk.get(k)).lower() for k in pk))
                if r is not None and not matches(ti.where, r, refs, ti.table):
                    out.append(Conflict(table=ti.table, pk=c.pk, reason="no longer satisfies the approved rule in production"))
        if not ti.exact or not ({"update", "delete"} & set(ti.operations)):
            continue
        covered = {tuple(str(c.pk.get(k)).lower() for k in pk) for c in by_table.get(ti.table, [])}
        for r in rows[ti.table]:
            if matches(ti.where, r, refs, ti.table) and tuple(str(r.get(k)).lower() for k in pk) not in covered:
                out.append(Conflict(table=ti.table, pk={k: r.get(k) for k in pk},
                                    reason="matches the approved rule in production but is not in the change set (new since the branch was taken)"))
    return out


def apply(conn: Connection, info: SchemaInfo, prod: str, cs: ChangeSet, intent: Intent | None = None) -> MergeResult:
    """Run inside the caller's transaction. Returns conflicts instead of raising; on ok=False the caller must roll back."""
    conn.execute("set local lock_timeout = '3s'")
    # Writers to these tables wait until the merge commits, so the checks below stay true while it applies.
    for name in info.parents_first():
        conn.execute(sql.SQL("lock table {} in share row exclusive mode").format(sql.Identifier(prod, name)))
    conflicts: list[Conflict] = []
    accounted = {(c.table, tuple(c.pk.values())) for c in cs.changes}  # rows the change set itself moves or deletes

    for c in cs.changes:
        cur = _current(conn, prod, c)
        if c.op == "insert" and cur is not None:
            conflicts.append(Conflict(table=c.table, pk=c.pk, reason="a row with this key now exists in production"))
        elif c.op in ("update", "delete"):
            if cur is None:
                conflicts.append(Conflict(table=c.table, pk=c.pk, reason="deleted in production since the branch was taken"))
            elif cur != c.old:
                diff = [k for k in cur if cur.get(k) != (c.old or {}).get(k)]
                conflicts.append(Conflict(table=c.table, pk=c.pk, reason=f"changed in production since the branch was taken ({', '.join(diff)})"))
        if c.op == "delete":
            conflicts += _orphaned_cascades(conn, info, prod, c, accounted)
    if intent is not None:
        conflicts += _rule_conflicts(conn, info, prod, cs, intent)
    if conflicts:
        return MergeResult(ok=False, conflicts=conflicts)

    snap = f"{prod}_premerge"
    conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(snap)))
    conn.execute(sql.SQL("create schema {}").format(sql.Identifier(snap)))
    for t in info.tables:
        conn.execute(sql.SQL("create table {} as select * from {}").format(sql.Identifier(snap, t), sql.Identifier(prod, t)))

    applied: dict[str, dict[str, int]] = {}
    bump = lambda t, op: applied.setdefault(t, {"insert": 0, "update": 0, "delete": 0}).__setitem__(op, applied[t][op] + 1)  # noqa: E731
    order = {t: i for i, t in enumerate(info.parents_first())}
    inserts = sorted((c for c in cs.changes if c.op == "insert"), key=lambda c: order[c.table])
    updates = [c for c in cs.changes if c.op == "update"]
    deletes = sorted((c for c in cs.changes if c.op == "delete"), key=lambda c: -order[c.table])

    for c in inserts:
        tb = info.tables[c.table]
        cols = tb.writable(list(c.new or {}))
        over = sql.SQL(" overriding system value") if tb.identity_always else sql.SQL("")
        conn.execute(sql.SQL("insert into {} ({}){} values ({})").format(
            sql.Identifier(prod, c.table), sql.SQL(", ").join(map(sql.Identifier, cols)), over,
            sql.SQL(", ").join(sql.Placeholder() * len(cols))), [(c.new or {})[k] for k in cols])
        bump(c.table, "insert")
    for c in updates:
        w, params = _where(c.pk)
        cols = info.tables[c.table].writable(c.changed)  # generated columns recompute; the post-condition compares them
        if not cols:
            bump(c.table, "update")
            continue
        sets = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in cols)
        conn.execute(sql.SQL("update {} set {} where {}").format(sql.Identifier(prod, c.table), sets, w),
                     [(c.new or {})[k] for k in cols] + params)
        bump(c.table, "update")
    for c in deletes:
        w, params = _where(c.pk)
        conn.execute(sql.SQL("delete from {} where {}").format(sql.Identifier(prod, c.table), w), params)
        bump(c.table, "delete")

    # Post-condition: what actually changed in production must be exactly what was approved.
    actual = diffmod.compute(conn, info, snap, prod, allow_triggers=True)
    conn.execute(sql.SQL("drop schema {} cascade").format(sql.Identifier(snap)))
    key = lambda c: (c.table, c.op, tuple(sorted(c.pk.items())), tuple(sorted((c.new or {}).items())))  # noqa: E731
    want, got = sorted(map(key, cs.changes)), sorted(map(key, actual.changes))
    if want != got:
        extra = [c for c in actual.changes if key(c) not in set(want)]
        return MergeResult(ok=False, postcondition="failed", conflicts=[
            Conflict(table=c.table, pk=c.pk, reason=f"merge would also {c.op} this row (not in the approved change set)") for c in extra[:20]]
            or [Conflict(table="*", pk={}, reason="production result differs from the approved change set")])
    return MergeResult(ok=True, applied=applied, postcondition="exact")
