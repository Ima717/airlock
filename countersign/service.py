"""Orchestration used by the API and the evaluation: branch → run → diff → check → merge."""
from __future__ import annotations

import psycopg

from . import agent_sql, checks, diff, sandbox
from .core import db
from .intent import Intent
from .merge import Conflict, MergeResult, apply
from .model import ChangeSet
from .schema_info import inspect


def open_branch(sid: str, task_id: int) -> tuple[str, str]:
    with db.tx() as conn:
        conn.execute("set transaction isolation level repeatable read")
        base, br = sandbox.branch(conn, sid, task_id)
        agent_sql.grant_branch(conn, sid, br)
    return base, br


def run_sql(sid: str, branch_schema: str, text: str) -> dict:
    with db.tx() as conn:
        return agent_sql.run(conn, sid, branch_schema, text)


def evaluate(sid: str, base: str, branch_schema: str, intent: Intent | None) -> tuple[ChangeSet, checks.Verdict]:
    cs, v, _ = evaluate_full(sid, base, branch_schema, intent)
    return cs, v


def evaluate_full(sid: str, base: str, branch_schema: str, intent: Intent | None):
    """Diff, the base rows (for exact scope and cross-table conditions), and the verdict."""
    with db.tx() as conn:
        info = inspect(conn, sandbox.prod_schema(sid))
        cs = diff.compute(conn, info, base, branch_schema)
        rows = diff.snapshot(conn, info, base)
    return cs, checks.check(intent, cs, info, base=rows), rows


def merge(sid: str, cs: ChangeSet, intent: Intent | None = None) -> MergeResult:
    """All or nothing: any conflict, a failed post-condition or a database error rolls the whole transaction back."""
    result: MergeResult | None = None
    with db.pool().connection() as conn:
        try:
            with conn.transaction():
                info = inspect(conn, sandbox.prod_schema(sid))
                result = apply(conn, info, sandbox.prod_schema(sid), cs, intent)
                if not result.ok:
                    raise psycopg.Rollback()
        except psycopg.errors.LockNotAvailable:
            return MergeResult(ok=False, postcondition="not run",
                               conflicts=[Conflict(table="*", pk={}, reason="production is busy (lock timeout); nothing was applied")])
        except psycopg.Error as e:
            msg = (getattr(e, "diag", None) and e.diag.message_primary) or type(e).__name__
            return MergeResult(ok=False, postcondition="not run",
                               conflicts=[Conflict(table="*", pk={}, reason=f"the database refused the merge ({msg}); nothing was applied")])
    assert result is not None
    return result
