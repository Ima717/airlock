"""Append-only trace of every step of an agent run, so judges can read what happened."""
from __future__ import annotations

import uuid
from typing import Any

from psycopg.types.json import Jsonb

from .db import tx


class Trace:
    def __init__(self, run_id: uuid.UUID | None = None) -> None:
        self.run_id = run_id or uuid.uuid4()
        self._seq = 0

    def emit(self, kind: str, payload: dict[str, Any]) -> None:
        self._seq += 1
        with tx() as conn:
            conn.execute(
                "insert into core.trace_events(run_id, seq, kind, payload) values (%s, %s, %s, %s)",
                (self.run_id, self._seq, kind, Jsonb(payload)),
            )


def read(run_id: uuid.UUID) -> list[dict[str, Any]]:
    with tx() as conn:
        return conn.execute(
            "select seq, kind, payload, at from core.trace_events where run_id = %s order by seq", (run_id,)
        ).fetchall()
