"""Postgres access. One small pool; every module goes through here."""
from __future__ import annotations

import atexit
import logging
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import settings

_pool: ConnectionPool | None = None
_log = logging.getLogger("countersign.db")


def candidates(conninfo: str) -> list[str]:
    """The configured address, plus Supabase's direct host when the configured one is its pooler.

    The session pooler is IPv4; the direct host is IPv6. If one route from the hosting provider stops
    carrying packets (it has happened from Fly's Frankfurt region), the other usually still works.
    The password and every other parameter are carried over unchanged."""
    try:
        params = conninfo_to_dict(conninfo)
    except psycopg.ProgrammingError:
        return [conninfo]
    host, user = str(params.get("host", "")), str(params.get("user", ""))
    if not host.endswith(".pooler.supabase.com") or not user.startswith("postgres."):
        return [conninfo]
    ref = user.split(".", 1)[1]
    direct = make_conninfo(**{**params, "host": f"db.{ref}.supabase.co", "port": "5432", "user": "postgres"})
    return [conninfo, direct]


class _FallbackConnection(psycopg.Connection):
    """Tries each route in turn, starting with the one that worked last."""
    _first = 0
    _logged = False

    @classmethod
    def connect(cls, conninfo: str = "", **kwargs):  # type: ignore[override]
        routes = candidates(conninfo)
        order = list(range(len(routes)))
        order.insert(0, order.pop(cls._first % len(routes)))
        last: Exception | None = None
        for i in order:
            try:
                conn = super().connect(routes[i], **kwargs)
            except psycopg.OperationalError as e:
                last = e
                continue
            if len(routes) > 1 and (i != cls._first or not cls._logged):
                _log.warning("database reached via the %s route", "pooler" if i == 0 else "direct")
                cls._logged = True
            cls._first = i
            return conn
        assert last is not None
        raise last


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
        _pool = ConnectionPool(settings.database_url, min_size=1, max_size=8, timeout=12, reset=_reset,
                               connection_class=_FallbackConnection,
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
