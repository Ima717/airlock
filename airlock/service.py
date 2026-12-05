"""Orchestration used by the API and the evaluation: branch → run → diff → check → merge."""
from __future__ import annotations

import psycopg

from . import agent_sql, checks, diff, sandbox
from .core import db
from .intent import Intent
from .merge import MergeResult, apply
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
    with db.tx() as conn:
        info = inspect(conn, sandbox.prod_schema(sid))
        cs = diff.compute(conn, info, base, branch_schema)
    return cs, checks.check(intent, cs, info)


def merge(sid: str, cs: ChangeSet) -> MergeResult:
    """All or nothing: any conflict or a failed post-condition rolls the whole transaction back."""
    result: MergeResult | None = None
    with db.pool().connection() as conn:
        try:
            with conn.transaction():
                info = inspect(conn, sandbox.prod_schema(sid))
                result = apply(conn, info, sandbox.prod_schema(sid), cs)
                if not result.ok:
                    raise psycopg.Rollback()
        except psycopg.errors.LockNotAvailable:
            return MergeResult(ok=False, postcondition="not run", conflicts=[])
    assert result is not None
    return result
