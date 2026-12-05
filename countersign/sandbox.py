"""Per-visitor sandboxes and per-task branches, as Postgres schemas.

Each visitor gets a private "production" schema seeded with the synthetic CRM.
Each task gets a frozen base copy and a writable branch copy of it. The copies
are small, so a copy per task is cheap and keeps every judge's session isolated
from every other judge's.
"""
from __future__ import annotations

import re
import secrets

from psycopg import Connection, sql

from . import crm
from .schema_info import inspect

SID_RX = re.compile(r"^[a-z0-9]{10}$")

STATE_DDL = """
create schema if not exists countersign;
create table if not exists countersign.sessions (
  id text primary key,
  created_at timestamptz not null default now(),
  last_seen timestamptz not null default now()
);
create table if not exists countersign.tasks (
  id bigserial primary key,
  session_id text not null references countersign.sessions(id) on delete cascade,
  task text not null,
  agent text not null,
  status text not null,
  intent jsonb,
  verdict jsonb,
  explanation jsonb,
  merge jsonb,
  fault text,
  trace_id uuid,
  base text,
  branch text,
  changes jsonb,
  error text,
  writes jsonb,
  source_run bigint,
  created_at timestamptz not null default now()
);
alter table countersign.tasks add column if not exists fault text;
alter table countersign.tasks add column if not exists trace_id uuid;
alter table countersign.tasks add column if not exists base text;
alter table countersign.tasks add column if not exists branch text;
alter table countersign.tasks add column if not exists changes jsonb;
alter table countersign.tasks add column if not exists error text;
alter table countersign.tasks add column if not exists writes jsonb;
alter table countersign.tasks add column if not exists source_run bigint;
alter table countersign.tasks add column if not exists labels jsonb;
alter table countersign.tasks add column if not exists approved_mode text;
create table if not exists countersign.audit (
  id bigserial primary key,
  session_id text not null,
  task_id bigint,
  at timestamptz not null default now(),
  event text not null,
  payload jsonb not null default '{}'
);
"""


def migrate(conn: Connection) -> None:
    conn.execute(STATE_DDL)


def new_sid() -> str:
    return "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(10))


def prod_schema(sid: str) -> str:
    if not SID_RX.match(sid):
        raise ValueError("bad session id")
    return f"s_{sid}"


def ensure(conn: Connection, sid: str, seed: int = 7) -> bool:
    """Create the visitor's sandbox if missing. Returns True when it was created."""
    schema = prod_schema(sid)
    exists = conn.execute("select 1 from pg_namespace where nspname = %s", (schema,)).fetchone()
    conn.execute("insert into countersign.sessions(id) values (%s) on conflict (id) do update set last_seen = now()", (sid,))
    if exists:
        return False
    conn.execute(sql.SQL("create schema {}").format(sql.Identifier(schema)))
    crm.create(conn, schema, seed=seed)
    return True


def reset(conn: Connection, sid: str) -> None:
    drop_all(conn, sid)
    ensure(conn, sid)


def clone(conn: Connection, src: str, dst: str) -> None:
    """Copy every table of `src` into a new schema `dst`, with its keys, checks and foreign keys."""
    info = inspect(conn, src)
    conn.execute(sql.SQL("create schema {}").format(sql.Identifier(dst)))
    for t in info.parents_first():
        tb = info.tables[t]
        cols = sql.SQL(", ").join(map(sql.Identifier, tb.writable(tb.columns)))
        conn.execute(sql.SQL("create table {} (like {} including all)").format(sql.Identifier(dst, t), sql.Identifier(src, t)))
        conn.execute(sql.SQL("insert into {} ({}) overriding system value select {} from {}").format(
            sql.Identifier(dst, t), cols, cols, sql.Identifier(src, t)))
        for col in tb.identity:  # the copy gets its own identity sequence: start it after the copied rows
            conn.execute(sql.SQL("select setval(pg_get_serial_sequence({}, {}), coalesce(max({}), 1), max({}) is not null) from {}").format(
                sql.Literal(f'{sql.Identifier(dst, t).as_string(conn)}'), sql.Literal(col), sql.Identifier(col), sql.Identifier(col),
                sql.Identifier(dst, t)))
    for fk in info.fks:
        # A parent in another schema (e.g. Supabase's auth.users) stays where it is; the copy points at it.
        parent = sql.Identifier(fk.parent_schema, fk.parent) if fk.parent_schema else sql.Identifier(dst, fk.parent)
        conn.execute(sql.SQL("alter table {} add foreign key ({}) references {} ({}) on delete {}").format(
            sql.Identifier(dst, fk.child), sql.SQL(", ").join(map(sql.Identifier, fk.child_cols)),
            parent, sql.SQL(", ").join(map(sql.Identifier, fk.parent_cols)), sql.SQL(fk.on_delete)))


def branch(conn: Connection, sid: str, task_id: int) -> tuple[str, str]:
    """Take a consistent base copy and a writable branch copy of the visitor's production."""
    prod = prod_schema(sid)
    base, br = f"{prod}_t{task_id}_base", f"{prod}_t{task_id}"
    clone(conn, prod, base)
    clone(conn, base, br)
    return base, br


def drop_task(conn: Connection, sid: str, task_id: int) -> None:
    prod = prod_schema(sid)
    for s in (f"{prod}_t{task_id}", f"{prod}_t{task_id}_base"):
        conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(s)))


def drop_all(conn: Connection, sid: str) -> None:
    prod = prod_schema(sid)
    rows = conn.execute("select nspname from pg_namespace where nspname = %s or nspname like %s", (prod, prod + "\\_t%")).fetchall()
    for r in rows:
        conn.execute(sql.SQL("drop schema if exists {} cascade").format(sql.Identifier(r["nspname"])))


def expire(conn: Connection, max_age_minutes: int = 120, keep: int = 150) -> int:
    """Drop sandboxes idle for too long, and the oldest beyond `keep`. Returns how many were dropped."""
    rows = conn.execute(
        """select id from countersign.sessions
           where last_seen < now() - make_interval(mins => %s)
              or id not in (select id from countersign.sessions order by last_seen desc limit %s)""",
        (max_age_minutes, keep)).fetchall()
    for r in rows:
        drop_all(conn, r["id"])
        conn.execute("delete from countersign.sessions where id = %s", (r["id"],))
    return len(rows)
