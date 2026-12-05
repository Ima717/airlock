"""Postgres access. One small pool; every module goes through here."""
from __future__ import annotations

import atexit
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import settings

_pool: ConnectionPool | None = None


def _reset(conn) -> None:
    """Every connection goes back to the pool clean: no temp tables, roles or settings survive a visitor."""
    conn.autocommit = True
    try:
        conn.execute("discard temp")  # not DISCARD ALL: psycopg keeps prepared statements across checkouts
        conn.execute("reset all")
    finally:
        conn.autocommit = False


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(settings.database_url, min_size=1, max_size=8, timeout=8, reset=_reset,
                               kwargs={"row_factory": dict_row, "autocommit": False, "connect_timeout": 5}, open=True)
        atexit.register(_pool.close)
    return _pool


@contextmanager
def tx() -> Iterator[psycopg.Connection]:
    """One transaction: commit on success, roll back on any exception."""
    with pool().connection() as conn:
        with conn.transaction():
            yield conn


CORE_SCHEMA = """
create schema if not exists core;
create table if not exists core.llm_spend (
  day date primary key,
  reserved_usd numeric(12,6) not null default 0,
  spent_usd numeric(12,6) not null default 0
);
create table if not exists core.rate_events (
  ip_hash text not null,
  at timestamptz not null default now()
);
create index if not exists rate_events_ip_at on core.rate_events (ip_hash, at);
create table if not exists core.trace_events (
  run_id uuid not null,
  seq int not null,
  kind text not null,
  payload jsonb not null,
  at timestamptz not null default now(),
  primary key (run_id, seq)
);
"""


def migrate() -> None:
    with tx() as conn:
        conn.execute(CORE_SCHEMA)
