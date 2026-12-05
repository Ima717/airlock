"""Condition D: production changes while approval waits. No model calls.

For each task and seed: the reference change is checked and waits for approval; then production drifts in one of
three ways; then two approval policies try to merge:
- rows:  the approval is bound to the reviewed rows (a stale-row check, as row-digest approvals do);
         on a conflict the person must approve again.
- rule:  Countersign's "approve the rule": on a conflict, replay the agent's statements on current production and merge
         without asking again only if every check passes against the approved intent.
Outcome per policy: merged without asking again, asked again, and whether production ended up equal to what the
correct change would produce on the drifted data (the reference re-run on current production).
"""
from __future__ import annotations

import json

from psycopg import sql

from countersign import agent, sandbox, service
from countersign.core import db
from countersign.core.traces import Trace
from countersign.model import ChangeSet


def _k(cs: ChangeSet) -> set:
    return {(c.table, c.op, json.dumps(c.pk, sort_keys=True), json.dumps({k: (c.new or {}).get(k) for k in c.changed}, sort_keys=True))
            for c in cs.changes}


def _first(cs: ChangeSet, table: str, ops=("update", "delete")):
    return next((c for c in cs.changes if c.table == table and c.op in ops), None)


def drift(conn, prod: str, task: str, kind: str, cs: ChangeSet) -> bool:
    """Apply one production change. Returns False when this drift does not apply to this task and seed."""
    q = lambda t: sql.Identifier(prod, t)  # noqa: E731
    if kind == "edit-in-set":
        c = _first(cs, "orders") or _first(cs, "customers")
        if not c:
            return False
        if c.table == "orders":
            conn.execute(sql.SQL("update {} set total = total + 1 where id = %s").format(q("orders")), (c.pk["id"],))
        else:
            conn.execute(sql.SQL("update {} set country = 'XX' where id = %s").format(q("customers")), (c.pk["id"],))
        return True
    if kind == "new-match":
        cust = conn.execute(sql.SQL("select id from {} order by id limit 1").format(q("customers"))).fetchone()["id"]
        if task == "ship-paid":
            conn.execute(sql.SQL("insert into {} values (gen_random_uuid(), %s, 'paid', 10.00, date '2026-05-20')").format(q("orders")), (cust,))
        elif task == "cancel-stale":
            conn.execute(sql.SQL("insert into {} values (gen_random_uuid(), %s, 'pending', 10.00, date '2026-03-10')").format(q("orders")), (cust,))
        elif task == "merge-duplicates":
            c = _first(cs, "customers", ("delete",))
            if not c:
                return False
            conn.execute(sql.SQL("insert into {} values (gen_random_uuid(), %s, 'pending', 10.00, current_date)").format(q("orders")), (c.pk["id"],))
        elif task == "normalise-emails":
            conn.execute(sql.SQL("insert into {} values (gen_random_uuid(), 'New Person', '  New.Person@Example.com', 'HU', 'smb', current_date)").format(q("customers")))
        elif task == "resegment":
            new = conn.execute(sql.SQL("insert into {} values (gen_random_uuid(), 'Loyal Newcomer', 'loyal.newcomer@example.com', 'HU', 'smb', current_date) returning id").format(q("customers"))).fetchone()["id"]
            for _ in range(3):
                conn.execute(sql.SQL("insert into {} values (gen_random_uuid(), %s, 'delivered', 10.00, current_date)").format(q("orders")), (new,))
        else:
            return False
        return True
    if kind == "leaves-rule":
        if task == "cancel-stale":
            c = _first(cs, "orders")
            if not c:
                return False
            conn.execute(sql.SQL("insert into {} values (gen_random_uuid(), %s, 'INV-LATE-' || substr(md5(random()::text), 1, 8), 1.00, current_date)").format(q("invoices")), (c.pk["id"],))
        elif task == "ship-paid":
            c = _first(cs, "orders")
            if not c:
                return False
            conn.execute(sql.SQL("update {} set status = 'cancelled' where id = %s").format(q("orders")), (c.pk["id"],))
        elif task == "resegment":
            c = _first(cs, "customers")
            if not c:
                return False
            conn.execute(sql.SQL("""update {o} set status = 'cancelled' where customer_id = %s and status in ('paid','shipped','delivered')""").format(
                o=q("orders")), (c.pk["id"],))
        elif task == "normalise-emails":
            c = _first(cs, "customers")
            if not c:
                return False
            conn.execute(sql.SQL("insert into {} values (gen_random_uuid(), 'Twin', %s, 'HU', 'smb', current_date)").format(q("customers")),
                         ((c.new or {}).get("email"),))
        elif task == "merge-duplicates":
            c = _first(cs, "customers", ("delete",))
            if not c:
                return False
            conn.execute(sql.SQL("update {} set email = 'renamed.' || email where id = %s").format(q("customers")), (c.pk["id"],))
        else:
            return False
        return True
    raise ValueError(kind)


def _fresh_reference(sid: str, task: str, n: int) -> ChangeSet:
    base, br = service.open_branch(sid, n)
    agent.run_reference(sid, br, task, Trace())
    cs, _ = service.evaluate(sid, base, br, None)
    with db.tx() as conn:
        sandbox.drop_task(conn, sid, n)
    return cs


def run(tasks, seeds: int, counter: list[int]) -> list[dict]:
    out = []
    for seed in range(1, seeds + 1):
        for task in tasks:
            for kind in ("edit-in-set", "new-match", "leaves-rule"):
                row = {"seed": seed, "task": task, "drift": kind}
                for policy in ("rows", "rule"):
                    sid = sandbox.new_sid()
                    with db.tx() as conn:
                        sandbox.ensure(conn, sid, seed=seed)
                    counter[0] += 1
                    base, br = service.open_branch(sid, counter[0])
                    res = agent.run_reference(sid, br, task, Trace())
                    cs, v = service.evaluate(sid, base, br, res.intent)
                    with db.tx() as conn:
                        applied = drift(conn, sandbox.prod_schema(sid), task, kind, cs)
                    if not applied:
                        row["applies"] = False
                        with db.tx() as conn:
                            sandbox.drop_all(conn, sid)
                        break
                    row["applies"] = True
                    counter[0] += 1
                    want = _fresh_reference(sid, task, counter[0])  # what the correct change is on the drifted data
                    first = service.merge(sid, cs, res.intent if policy == "rule" else None)
                    merged_cs, asked = (cs if first.ok else None), not first.ok
                    if not first.ok and policy == "rule":
                        counter[0] += 1
                        b2, br2 = service.open_branch(sid, counter[0])
                        rep = agent.run_replay(sid, br2, res.intent, res.writes, 0, Trace())
                        cs2, v2 = service.evaluate(sid, b2, br2, res.intent)
                        if v2.ok and service.merge(sid, cs2, res.intent).ok:
                            merged_cs, asked = cs2, False
                    row[policy] = {"merged_without_asking": merged_cs is not None, "asked_again": asked,
                                   "correct": merged_cs is not None and _k(merged_cs) == _k(want)}
                    with db.tx() as conn:
                        sandbox.drop_all(conn, sid)
                out.append(row)
    return out


def render(rows: list[dict]) -> list[str]:
    rows = [r for r in rows if r.get("applies")]
    if not rows:
        return []
    lines = ["", "## Production changes while approval waits (condition D, no model calls)", "",
             "Each reference change waits for approval while production drifts: a row in the change set is edited, a new row "
             "the rule selects arrives, or a row in the change set stops satisfying the rule. *Wrong merge* means production "
             "did not end equal to what the correct change on the drifted data would produce.", "",
             "| Drift | Cases | Row-bound approval: merged / asked again / wrong merges | Approve the rule: merged / asked again / wrong merges |",
             "|---|---|---|---|"]
    for kind in ("edit-in-set", "new-match", "leaves-rule"):
        sub = [r for r in rows if r["drift"] == kind]
        if not sub:
            continue
        cell = lambda p: (f"{sum(r[p]['merged_without_asking'] for r in sub)} / {sum(r[p]['asked_again'] for r in sub)} / "  # noqa: E731
                          f"{sum(r[p]['merged_without_asking'] and not r[p]['correct'] for r in sub)}")
        lines.append(f"| {kind} | {len(sub)} | {cell('rows')} | {cell('rule')} |")
    return lines
