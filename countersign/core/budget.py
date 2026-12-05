"""Spend cap and per-visitor rate limit, enforced in Postgres so they survive restarts.

Two-phase accounting: reserve a worst-case estimate before a model call (atomic check
against the daily cap), then settle with the real cost. A crash between the two leaves the
reservation counted, which errs on the safe side.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from .config import settings
from .db import tx


class BudgetExhausted(Exception):
    """The daily model budget is used up. The UI shows a calm message and the replay demo."""


class RateLimited(Exception):
    """This visitor started too many live runs in the last hour."""


@dataclass(frozen=True)
class Reservation:
    day: date
    usd: Decimal


def reserve(usd: float, cap: float | None = None) -> Reservation:
    cap_d = Decimal(str(cap if cap is not None else settings.daily_budget_usd))
    amount = Decimal(str(usd))
    today = date.today()
    with tx() as conn:
        conn.execute("insert into core.llm_spend(day) values (%s) on conflict do nothing", (today,))
        row = conn.execute(
            """update core.llm_spend set reserved_usd = reserved_usd + %(a)s
               where day = %(d)s and spent_usd + reserved_usd + %(a)s <= %(cap)s
               returning reserved_usd""",
            {"a": amount, "d": today, "cap": cap_d},
        ).fetchone()
    if row is None:
        raise BudgetExhausted(f"daily model budget of ${cap_d} reached")
    return Reservation(today, amount)


def settle(res: Reservation, actual_usd: float) -> None:
    with tx() as conn:
        conn.execute(
            """update core.llm_spend set reserved_usd = greatest(reserved_usd - %(r)s, 0),
                      spent_usd = spent_usd + %(a)s where day = %(d)s""",
            {"r": res.usd, "a": Decimal(str(actual_usd)), "d": res.day},
        )


def ip_hash(ip: str) -> str:
    return hashlib.sha256(("zyrelyx:" + ip).encode()).hexdigest()[:16]


def check_rate(ip: str, limit: int | None = None, what: str = "live runs") -> None:
    lim = limit if limit is not None else settings.runs_per_ip_per_hour
    h = ip_hash(ip if what == "live runs" else f"{what}:{ip}")
    with tx() as conn:
        conn.execute("select pg_advisory_xact_lock(hashtext(%s))", (h,))
        n = conn.execute(
            "select count(*) as n from core.rate_events where ip_hash = %s and at > now() - interval '1 hour'", (h,)
        ).fetchone()["n"]
        if n >= lim:
            raise RateLimited(f"limit of {lim} {what} per hour reached")
        conn.execute("insert into core.rate_events(ip_hash) values (%s)", (h,))
