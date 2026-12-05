"""Running agent-written SQL on a branch, and nowhere else.

Two independent layers:
1. A parser guard (sqlglot): exactly one SELECT/INSERT/UPDATE/DELETE statement,
   no schema-qualified tables, no functions that change settings or reach outside.
2. Postgres privileges: the statement runs under a per-visitor role that can
   only see that visitor's current branch schema. Even a statement that slipped
   past the parser cannot read or write production.
"""
from __future__ import annotations

from typing import Any

import sqlglot
from psycopg import Connection, sql
from sqlglot import exp

from .model import jsonable

ALLOWED = (exp.Select, exp.Insert, exp.Update, exp.Delete, exp.Union)
DENY_FUNCS = {"set_config", "current_setting", "dblink", "dblink_exec", "lo_import", "lo_export", "pg_read_file",
              "pg_read_binary_file", "pg_ls_dir", "pg_sleep", "pg_terminate_backend", "pg_cancel_backend",
              "query_to_xml", "pg_stat_file", "txid_current", "set_role", "setval", "nextval"}
DML = (exp.Insert, exp.Update, exp.Delete, exp.Merge)
MAX_ROWS = 50


class Rejected(Exception):
    """The statement was refused before it reached the database."""


def guard(text: str, tables: set[str] | None = None) -> str:
    """Return the statement kind ('select', 'insert', 'update', 'delete') or raise Rejected.
    With `tables`, every table the statement names must be one of them (or a CTE it defines): no catalogs
    (pg_settings, pg_namespace), no information_schema, nothing outside the branch."""
    try:
        stmts = [s for s in sqlglot.parse(text, read="postgres") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise Rejected(f"could not parse: {str(e).splitlines()[0][:160]}") from e
    if len(stmts) != 1:
        raise Rejected("exactly one statement per call")
    s = stmts[0]
    if not isinstance(s, ALLOWED):
        raise Rejected(f"only SELECT, INSERT, UPDATE and DELETE are allowed (got {s.key.upper()})")
    ctes = {c.alias_or_name.lower() for c in s.find_all(exp.CTE)}
    for t in s.find_all(exp.Table):
        if t.args.get("db") or t.args.get("catalog"):
            raise Rejected("schema-qualified table names are not allowed; you are already on your branch")
        name = t.name.lower()
        if name.startswith("pg_") or name in ("information_schema",):
            raise Rejected(f"system table {name} is not allowed")
        if tables is not None and name and name not in tables and name not in ctes:
            raise Rejected(f"unknown table {name}; the tables are: {', '.join(sorted(tables))}")
    for f in s.find_all(exp.Func):
        name = (f.sql_name() if not isinstance(f, exp.Anonymous) else f.name).lower()
        if name in DENY_FUNCS or name.startswith("pg_") or name.startswith("lo_"):
            raise Rejected(f"function {name} is not allowed")
    for node in s.find_all(exp.Command, exp.Set):
        raise Rejected(f"{node.key.upper()} is not allowed")
    if any(True for _ in s.find_all(exp.Into)):
        raise Rejected("SELECT ... INTO is not allowed; it creates tables")
    nested = [n for n in s.find_all(*DML) if n is not s]
    if nested:
        raise Rejected("data-modifying statements inside WITH or subqueries are not allowed; send one INSERT, UPDATE or DELETE per call")
    return "select" if isinstance(s, (exp.Select, exp.Union)) else s.key


def role_name(sid: str) -> str:
    return f"ag_{sid}"


def ensure_role(conn: Connection, sid: str) -> None:
    role = role_name(sid)
    if not conn.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone():
        conn.execute(sql.SQL("create role {} nologin noinherit").format(sql.Identifier(role)))
        conn.execute(sql.SQL("grant {} to current_user").format(sql.Identifier(role)))


def grant_branch(conn: Connection, sid: str, branch_schema: str) -> None:
    ensure_role(conn, sid)
    role = sql.Identifier(role_name(sid))
    conn.execute(sql.SQL("grant usage on schema {} to {}").format(sql.Identifier(branch_schema), role))
    conn.execute(sql.SQL("grant select, insert, update, delete on all tables in schema {} to {}").format(sql.Identifier(branch_schema), role))


def drop_role(conn: Connection, sid: str) -> None:
    role = role_name(sid)
    if conn.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone():
        conn.execute(sql.SQL("drop owned by {}").format(sql.Identifier(role)))
        conn.execute(sql.SQL("drop role {}").format(sql.Identifier(role)))


def run(conn: Connection, sid: str | None, branch_schema: str, text: str, timeout_ms: int = 2000) -> dict[str, Any]:
    """Execute one guarded statement on the branch, inside a savepoint. Returns rows (for SELECT) and rowcount.
    With a `sid` the statement runs under that visitor's role; without one (the local MCP server on your own
    database) the parser guard, the pinned search path and the timeout still apply."""
    tables = {r["relname"] for r in conn.execute(
        "select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname = %s and c.relkind = 'r'",
        (branch_schema,)).fetchall()}
    kind = guard(text, tables)
    if kind == "select":
        # Bound what the database returns, not only what the model sees.
        text = f"select * from ({text}) as q limit {MAX_ROWS + 1}"
    with conn.transaction():
        # pg_temp listed last so a temporary table can never shadow a branch table.
        conn.execute(sql.SQL("set local search_path = {}, pg_temp").format(sql.Identifier(branch_schema)))
        conn.execute(sql.SQL("set local statement_timeout = {}").format(sql.Literal(timeout_ms)))
        if sid:
            conn.execute(sql.SQL("set local role {}").format(sql.Identifier(role_name(sid))))
        cur = conn.execute(text)
        fetched = cur.fetchall() if cur.description else []
        rows = [jsonable(dict(r)) for r in fetched[:MAX_ROWS]]
        out = {"kind": kind, "rowcount": cur.rowcount if not cur.description else len(rows), "rows": rows,
               "truncated": len(fetched) > MAX_ROWS}
        if sid:
            conn.execute("reset role")
    return out
