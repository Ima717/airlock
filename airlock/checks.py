"""Deterministic conformance checks: does the real diff match the declared intent and the policies?

No model is involved here. Every check returns the offending rows, so a human
(or the agent, on retry) sees exactly what broke the contract.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from .intent import Intent, matches
from .model import ChangeSet, RowChange
from .schema_info import SchemaInfo

SAMPLE = 8


class Policy(BaseModel):
    protected_tables: dict[str, list[str]] = {"invoices": ["update", "delete"]}  # table -> forbidden ops
    protected_columns: dict[str, list[str]] = {"customers": ["id"], "orders": ["id", "total"], "invoices": ["amount", "number"]}
    max_total_rows: int = 200


class Check(BaseModel):
    id: str
    ok: bool
    title: str
    detail: str
    rows: list[dict[str, Any]] = []


class Verdict(BaseModel):
    ok: bool
    checks: list[Check]
    summary: dict[str, dict[str, int]]
    total: int


def _row_view(c: RowChange) -> dict[str, Any]:
    return {"table": c.table, "op": c.op, "pk": c.pk, "changed": c.changed, "row": c.target()}


def _cascade_sources(info: SchemaInfo, table: str) -> list[str]:
    return [fk.parent for fk in info.fks if fk.child == table and fk.on_delete in ("cascade", "set null", "set default")]


def check(intent: Intent | None, cs: ChangeSet, info: SchemaInfo, policy: Policy | None = None) -> Verdict:
    policy = policy or Policy()
    out: list[Check] = []
    by_table = cs.by_table()

    if intent is None:
        out.append(Check(id="intent.present", ok=False, title="Intent declared",
                         detail="The agent changed data without declaring an intent."))
        return Verdict(ok=False, checks=out, summary=cs.summary(), total=len(cs.changes))

    bad_names = [t.table for t in intent.tables if t.table not in info.tables]
    bad_cols = [f"{t.table}.{c}" for t in intent.tables if t.table in info.tables
                for c in t.columns + [w.col for w in t.where] if c not in info.tables[t.table].columns]
    out.append(Check(id="intent.valid", ok=not (bad_names or bad_cols), title="Intent refers to real tables and columns",
                     detail="ok" if not (bad_names or bad_cols) else f"Unknown: {', '.join(bad_names + bad_cols)}"))

    out.append(Check(id="changes.nonempty", ok=bool(cs.changes), title="The task changed something",
                     detail=f"{len(cs.changes)} row changes" if cs.changes else "No rows changed; nothing to merge."))

    # 1. Tables: every changed table must be declared. Indirect changes (cascades) are named as such.
    undeclared = {t: rows for t, rows in by_table.items() if intent.for_table(t) is None}
    detail = "All changed tables were declared."
    if undeclared:
        parts = []
        for t, rows in undeclared.items():
            src = [p for p in _cascade_sources(info, t) if p in by_table]
            how = f" (indirect: cascades from {', '.join(src)})" if src else ""
            parts.append(f"{len(rows)} {t}{how}")
        detail = "Changed but not declared: " + "; ".join(parts)
    out.append(Check(id="scope.tables", ok=not undeclared, title="Only declared tables changed", detail=detail,
                     rows=[_row_view(c) for rows in undeclared.values() for c in rows][:SAMPLE]))

    # 2. Operations, 3. columns, 4. row bound, 5. predicate: per declared table.
    op_bad, col_bad, pred_bad, bound_bad = [], [], [], []
    for t, rows in by_table.items():
        ti = intent.for_table(t)
        if ti is None:
            continue
        op_bad += [c for c in rows if c.op not in ti.operations]
        col_bad += [c for c in rows if c.op == "update" and not set(c.changed) <= set(ti.columns)]
        pred_bad += [c for c in rows if ti.where and not matches(ti.where, c.target() or {})]
        if len(rows) > ti.max_rows:
            bound_bad.append(f"{t}: {len(rows)} > {ti.max_rows}")
    out.append(Check(id="scope.operations", ok=not op_bad, title="Only declared operations",
                     detail="ok" if not op_bad else f"{len(op_bad)} rows used an undeclared operation",
                     rows=[_row_view(c) for c in op_bad[:SAMPLE]]))
    out.append(Check(id="scope.columns", ok=not col_bad, title="Updates touch only declared columns",
                     detail="ok" if not col_bad else f"{len(col_bad)} updates changed undeclared columns",
                     rows=[_row_view(c) for c in col_bad[:SAMPLE]]))
    out.append(Check(id="bound.rows", ok=not bound_bad, title="Within the declared row bound",
                     detail="ok" if not bound_bad else "; ".join(bound_bad)))
    out.append(Check(id="predicate", ok=not pred_bad, title="Every changed row matches the declared condition",
                     detail="ok" if not pred_bad else f"{len(pred_bad)} rows fall outside the declared condition",
                     rows=[_row_view(c) for c in pred_bad[:SAMPLE]]))
    unbounded = [t.table for t in intent.tables if not t.where and t.table in by_table]
    if unbounded:
        out.append(Check(id="intent.unbounded", ok=True, title="Unconditioned intent (warning)",
                         detail=f"No row condition declared for: {', '.join(unbounded)}. Review the row bound carefully."))

    # 6. Policies: hold whatever the intent says.
    prot = [c for c in cs.changes if c.op in policy.protected_tables.get(c.table, [])]
    prot += [c for c in cs.changes if c.op == "update" and set(c.changed) & set(policy.protected_columns.get(c.table, []))]
    out.append(Check(id="policy.protected", ok=not prot, title="Protected tables and columns untouched",
                     detail="ok" if not prot else f"{len(prot)} changes hit protected data",
                     rows=[_row_view(c) for c in prot[:SAMPLE]]))
    out.append(Check(id="policy.ceiling", ok=len(cs.changes) <= policy.max_total_rows, title="Under the hard ceiling",
                     detail=f"{len(cs.changes)} of at most {policy.max_total_rows} row changes"))

    return Verdict(ok=all(c.ok for c in out), checks=out, summary=cs.summary(), total=len(cs.changes))
