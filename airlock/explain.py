"""Plain-English explanation of a verdict. Deterministic, so it is always available and never invents anything."""
from __future__ import annotations

from .checks import Verdict
from .intent import Intent


def explain(intent: Intent | None, v: Verdict) -> dict:
    changed = ", ".join(f"{n} {t} ({', '.join(f'{k} {c}' for k, c in ops.items() if c)})" for t, ops in v.summary.items()
                        for n in [sum(ops.values())]) or "nothing"
    failed = [c for c in v.checks if not c.ok]
    if not intent:
        return {"headline": "Blocked: the agent changed data without saying what it meant to change.", "changed": changed,
                "reasons": [], "recommendation": "Reject."}
    if v.ok:
        return {"headline": "Every changed row and value matches what the agent declared, no matching row was left out, and no policy is touched.",
                "changed": changed, "reasons": [], "recommendation": "Safe to approve: the merge applies exactly this change set or nothing."}
    reasons = [f"{c.title}: {c.detail}" for c in failed]
    return {"headline": f"Blocked: {len(failed)} check{'s' if len(failed) > 1 else ''} failed. The data does not match what the agent declared.",
            "changed": changed, "reasons": reasons,
            "recommendation": "Reject. The agent receives these failures as typed feedback and can retry on a fresh branch."}


def feedback(v: Verdict) -> str:
    lines = []
    for c in v.checks:
        if not c.ok:
            lines.append(f"- {c.id}: {c.detail}")
            for r in c.rows[:4]:
                lines.append(f"    {r['op']} {r['table']} {r['pk']}")
    return "\n".join(lines)
