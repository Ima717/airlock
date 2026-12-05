"""Human-readable names for the ids an intent lists, so the approver reads people and orders, not UUIDs."""
from __future__ import annotations

from typing import Any

from .intent import UUID_RX, Intent


def _ids(intent: Intent) -> set[str]:
    out: set[str] = set()
    for t in intent.tables:
        for c in t.where:
            vals = c.value if isinstance(c.value, list) else [c.value]
            out |= {str(v).lower() for v in vals if v is not None and UUID_RX.match(str(v))}
        for a in t.set:
            for k, v in (a.map or {}).items():
                out |= {str(x).lower() for x in (k, v) if x is not None and UUID_RX.match(str(x))}
    return out


def for_intent(intent: Intent | None, rows: dict[str, list[dict[str, Any]]]) -> dict[str, str]:
    if intent is None:
        return {}
    want = _ids(intent)
    out: dict[str, str] = {}
    for r in rows.get("customers", []):
        k = str(r.get("id")).lower()
        if k in want:
            out[k] = f"{r.get('name')} <{str(r.get('email') or '').strip()}>, registered {str(r.get('created_at'))[:10]}"
    for r in rows.get("orders", []):
        k = str(r.get("id")).lower()
        if k in want:
            out[k] = f"order {k[:8]} of {str(r.get('placed_at'))[:10]}, {r.get('status')}, {r.get('total')}"
    return out
