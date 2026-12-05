"""Countersign as an MCP server, for Claude Code, Cursor or any MCP client, on your own Postgres.

The agent gets tools to branch, read, declare its intent, write and check. It gets no tool to merge:
merging is the person's step (`python -m countersign.cli merge ...`, printed by `check`), so the
agent's declaration is always countersigned by someone else.

    {"mcpServers": {"countersign": {"command": "python", "args": ["-m", "countersign.mcp_server"],
      "env": {"COUNTERSIGN_DSN": "postgresql://...", "COUNTERSIGN_SCHEMA": "public"}}}}
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from pydantic import ValidationError

from . import agent_sql, checks, diff, explain, sandbox
from .intent import Intent
from .schema_info import inspect

NAME_RX = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
STATE_DIR = Path(os.environ.get("COUNTERSIGN_STATE", Path.home() / ".countersign"))


class TaskError(Exception):
    """A refusal the agent should read and act on."""


class Workbench:
    """The tools, independent of the MCP transport (so they are testable as plain functions)."""

    def __init__(self, dsn: str, schema: str = "public", state_dir: Path = STATE_DIR) -> None:
        self.dsn, self.schema, self.state_dir = dsn, schema, state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def _conn(self) -> psycopg.Connection:
        return psycopg.connect(self.dsn, row_factory=dict_row, autocommit=True)

    def _file(self, task: str) -> Path:
        return self.state_dir / f"{task}.json"

    def _load(self, task: str) -> dict[str, Any]:
        if not NAME_RX.match(task) or not self._file(task).exists():
            raise TaskError(f"unknown task {task!r}; call start_task first")
        return json.loads(self._file(task).read_text())

    def _save(self, task: str, st: dict[str, Any]) -> None:
        self._file(task).write_text(json.dumps(st, indent=1, default=str))

    def start_task(self, task: str) -> dict[str, Any]:
        if not NAME_RX.match(task):
            raise TaskError("task names are lowercase letters, digits and underscores, starting with a letter")
        with self._conn() as conn:
            info = inspect(conn, self.schema)
            if info.triggers:
                raise TaskError(f"tables with user triggers are not supported yet: {', '.join(info.triggers)}")
            missing_pk = [t for t, tb in info.tables.items() if not tb.pk]
            if missing_pk:
                raise TaskError(f"every table needs a primary key: {', '.join(missing_pk)}")
            with conn.transaction():
                conn.execute("set transaction isolation level repeatable read")
                sandbox.clone(conn, self.schema, f"{task}_base")
                sandbox.clone(conn, f"{task}_base", task)
        self._save(task, {"intent": None, "writes": [], "schema": self.schema})
        return {"task": task, "branch": task, "tables": {t: tb.columns for t, tb in info.tables.items()},
                "foreign_keys": [f"{fk.child}({', '.join(fk.child_cols)}) -> {fk.parent} on delete {fk.on_delete}" for fk in info.fks],
                "next": "Explore with query, then declare_intent before any write."}

    def query(self, task: str, sql: str) -> dict[str, Any]:
        self._load(task)
        return self._run(task, sql, write=False)

    def declare_intent(self, task: str, intent: dict[str, Any]) -> dict[str, Any]:
        st = self._load(task)
        if st["intent"] is not None:
            raise TaskError("intent already declared for this task")
        try:
            st["intent"] = Intent.model_validate(intent).model_dump()
        except ValidationError as e:
            raise TaskError(f"invalid intent: {e}") from e
        self._save(task, st)
        return {"ok": True, "next": "Make the change with execute, then call check."}

    def execute(self, task: str, sql: str) -> dict[str, Any]:
        st = self._load(task)
        if st["intent"] is None:
            raise TaskError("declare_intent before any write")
        out = self._run(task, sql, write=True)
        st["writes"].append(sql)
        self._save(task, st)
        return out

    def _run(self, task: str, sql: str, write: bool) -> dict[str, Any]:
        try:
            kind = agent_sql.guard(sql)
        except agent_sql.Rejected as e:
            raise TaskError(f"refused: {e}") from e
        if write and kind == "select":
            raise TaskError("execute is for INSERT, UPDATE or DELETE; use query for reads")
        if not write and kind != "select":
            raise TaskError("query is read-only; use execute for writes")
        with self._conn() as conn:
            try:
                return agent_sql.run(conn, None, task, sql)
            except agent_sql.Rejected as e:
                raise TaskError(f"refused: {e}") from e
            except psycopg.Error as e:
                raise TaskError(str(e).splitlines()[0][:300]) from e

    def check(self, task: str) -> dict[str, Any]:
        st = self._load(task)
        intent = Intent.model_validate(st["intent"]) if st["intent"] else None
        with self._conn() as conn:
            info = inspect(conn, f"{task}_base")
            cs = diff.compute(conn, info, f"{task}_base", task)
            v = checks.check(intent, cs, info, checks.Policy(protected_tables={}, protected_columns={}, max_total_rows=10_000),
                             base=diff.snapshot(conn, info, f"{task}_base"))
        intent_path = self.state_dir / f"{task}.intent.json"
        if st["intent"]:
            intent_path.write_text(json.dumps(st["intent"], indent=1))
        out = {"ok": v.ok, "explanation": explain.explain(intent, v), "summary": v.summary,
               "failed": [{"check": c.id, "detail": c.detail, "rows": c.rows[:5]} for c in v.checks if not c.ok]}
        if v.ok:
            out["for_the_person"] = ("Review the intent, then merge it yourself (the agent cannot): "
                                     f"python -m countersign.cli merge --dsn \"$COUNTERSIGN_DSN\" --prod {st['schema']} "
                                     f"--base {task}_base --branch {task} --intent {intent_path}")
        return out


def build_server():
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    wb = Workbench(os.environ["COUNTERSIGN_DSN"], os.environ.get("COUNTERSIGN_SCHEMA", "public"))
    server = MCPServer("countersign", instructions=(
        "Change Postgres data through a branch. start_task copies the schema; query reads; declare_intent states the "
        "change as rules (which rows, every one of them, the new value of each column) before any write; execute writes "
        "on the branch; check compares every changed row with the intent. You cannot merge: a person reviews and merges."))

    def wrap(fn):
        def call(*a, **kw):
            try:
                return fn(*a, **kw)
            except TaskError as e:
                raise ToolError(str(e)) from e
        call.__name__, call.__doc__ = fn.__name__, fn.__doc__
        return call

    @server.tool()
    def start_task(task: str) -> dict:
        """Copy the schema into a frozen base and a writable branch named after the task. Returns tables and keys."""
        return wrap(wb.start_task)(task)

    @server.tool()
    def query(task: str, sql: str) -> dict:
        """Run one read-only SELECT on the task's branch. At most 50 rows come back."""
        return wrap(wb.query)(task, sql)

    @server.tool()
    def declare_intent(task: str, intent: Intent) -> dict:
        """Declare the change before any write: per table the operations, a value rule for each updated column, conditions
        selecting exactly the rows to change (rules, not id lists, where possible), exact scope and a row ceiling."""
        return wrap(wb.declare_intent)(task, intent.model_dump())

    @server.tool()
    def execute(task: str, sql: str) -> dict:
        """Run one INSERT, UPDATE or DELETE on the task's branch, after declare_intent."""
        return wrap(wb.execute)(task, sql)

    @server.tool()
    def check(task: str) -> dict:
        """Compare every changed row (cascades included) and every row the intent selects with the intent."""
        return wrap(wb.check)(task)

    return server


if __name__ == "__main__":
    build_server().run(transport="stdio")
