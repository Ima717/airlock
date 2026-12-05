"""Deterministic conformance checks: does the real diff match the declared intent and the policies?

No model is involved here. Every check returns the offending rows, so a human
(or the agent, on retry) sees exactly what broke the contract.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from .intent import _MISSING, Intent, Refs, expected, matches, same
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


def check(intent: Intent | None, cs: ChangeSet, info: SchemaInfo, policy: Policy | None = None,
          base: dict[str, list[dict[str, Any]]] | None = None) -> Verdict:
    """`base`: every table's rows before the change (the frozen base copy), used for exact scope and
    referenced_by conditions. Missing base rows make those checks fail, never pass."""
    policy = policy or Policy()
    refs = Refs(base)
    out: list[Check] = []
    by_table = cs.by_table()

    if intent is None:
        out.append(Check(id="intent.present", ok=False, title="Intent declared",
                         detail="The agent changed data without declaring an intent."))
        return Verdict(ok=False, checks=out, summary=cs.summary(), total=len(cs.changes))

    bad_names = [t.table for t in intent.tables if t.table not in info.tables]
    bad_cols = [f"{t.table}.{c}" for t in intent.tables if t.table in info.tables
                for c in t.columns + [w.col for w in t.where] + [a.col for a in t.set] if c not in info.tables[t.table].columns]
    for t in intent.tables:
        for w in t.where:
            ref = w.value if w.op in ("referenced_by", "not_referenced_by") else (
                w.value.get("ref") if w.op in ("count_referencing", "references_where") else None)
            if ref is not None:
                rt, _, rc = str(ref).partition(".")
                if rt not in info.tables or rc not in info.tables[rt].columns:
                    bad_cols.append(f"{ref} (in {t.table}.{w.col} {w.op})")
            if w.op == "duplicate_under":
                cols = info.tables[t.table].columns if t.table in info.tables else []
                bad_cols += [f"{t.table}.{c} (in duplicate_under)" for c in w.value["keep_first_by"] if c not in cols]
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
        pred_bad += [c for c in rows if ti.where and not matches(ti.where, c.target() or {}, refs, t)]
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

    # 6. Values: every changed column got the value its rule declares.
    val_bad: list[tuple[RowChange, str]] = []
    unconstrained: list[str] = []
    for t, rows in by_table.items():
        ti = intent.for_table(t)
        if ti is None:
            continue
        for c in rows:
            # Every column with a declared rule, changed or not: "status becomes shipped" fails if status stayed "paid".
            # Inserts have no old value, so only constant rules apply to them.
            cols = sorted(set(c.changed) | {a.col for a in ti.set}) if c.op == "update" else (
                [a.col for a in ti.set if a.kind() == "to"] if c.op == "insert" else [])
            for col in cols:
                rule = ti.rule(col)
                if rule is None:
                    continue  # an undeclared column is already a scope.columns failure
                known, want = expected(rule, (c.old or {}).get(col))
                if not known:
                    unconstrained.append(f"{t}.{col}")
                    continue
                got = (c.new or {}).get(col)
                if want is _MISSING:
                    val_bad.append((c, f"{col}: old value {(c.old or {}).get(col)!r} is not in the declared map"))
                elif not same(got, want):
                    val_bad.append((c, f"{col}: got {got!r}, declared {want!r}"))
    out.append(Check(id="values", ok=not val_bad, title="Every changed value is the declared value",
                     detail="ok" if not val_bad else f"{len(val_bad)} changes set a value the intent does not declare (e.g. {val_bad[0][1]})",
                     rows=[{**_row_view(c), "why": why} for c, why in val_bad[:SAMPLE]]))
    if unconstrained:
        out.append(Check(id="values.unconstrained", ok=True, title="Unconstrained values (warning)",
                         detail=f"The intent allows any new value for: {', '.join(sorted(set(unconstrained)))}."))

    # 7. Exact scope: every existing row the condition selects was changed. Catches work left undone.
    missing: list[dict[str, Any]] = []
    no_base: list[str] = []
    for ti in intent.tables:
        if not ti.exact or not ({"update", "delete"} & set(ti.operations)) or ti.table not in info.tables:
            continue
        if base is None or ti.table not in base:
            no_base.append(ti.table)
            continue
        pk = info.tables[ti.table].pk
        done = {tuple(str(c.pk.get(k)).lower() for k in pk) for c in by_table.get(ti.table, []) if c.op in ti.operations and c.op != "insert"}
        for r in base[ti.table]:
            if matches(ti.where, r, refs, ti.table) and tuple(str(r.get(k)).lower() for k in pk) not in done:
                missing.append({"table": ti.table, "op": "missing", "pk": {k: r.get(k) for k in pk}, "changed": [], "row": r})
    out.append(Check(id="scope.complete", ok=not (missing or no_base), title="Every row the condition selects was changed",
                     detail=("ok" if not (missing or no_base) else
                             f"{len(missing)} rows match the declared condition but were left unchanged" if missing else
                             f"cannot verify: no base rows for {', '.join(no_base)}"),
                     rows=missing[:SAMPLE]))

    unbounded = [t.table for t in intent.tables if not t.where and t.table in by_table]
    if unbounded:
        out.append(Check(id="intent.unbounded", ok=True, title="Unconditioned intent (warning)",
                         detail=f"No row condition declared for: {', '.join(unbounded)}. Review the row bound carefully."))

    # 8. Policies: hold whatever the intent says.
    prot = [c for c in cs.changes if c.op in policy.protected_tables.get(c.table, [])]
    prot += [c for c in cs.changes if c.op == "update" and set(c.changed) & set(policy.protected_columns.get(c.table, []))]
    out.append(Check(id="policy.protected", ok=not prot, title="Protected tables and columns untouched",
                     detail="ok" if not prot else f"{len(prot)} changes hit protected data",
                     rows=[_row_view(c) for c in prot[:SAMPLE]]))
    out.append(Check(id="policy.ceiling", ok=len(cs.changes) <= policy.max_total_rows, title="Under the hard ceiling",
                     detail=f"{len(cs.changes)} of at most {policy.max_total_rows} row changes"))

    return Verdict(ok=all(c.ok for c in out), checks=out, summary=cs.summary(), total=len(cs.changes))
