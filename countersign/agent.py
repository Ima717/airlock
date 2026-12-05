"""Agents that work on a branch.

LiveAgent: Claude with four tools (query, declare_intent, execute, finish).
FaultAgent: replays a task's reference intent with one injected fault in the SQL;
it is always labelled as fault-injected, and exists to make the failure path
repeatable on camera and measurable in the evaluation.

Both emit trace events; the UI renders them as a timeline.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import ValidationError

from . import agent_sql, service
from .core import budget
from .core.config import settings
from .core.llm import Transient, _cost
from .core.traces import Trace
from .intent import Intent
from .tasks import TASKS

MAX_STEPS = 14

SCHEMA_NOTE = """Tables (PostgreSQL), all keys are UUIDs:
- customers(id, name, email, country, segment, created_at)
- orders(id, customer_id -> customers ON DELETE CASCADE, status in pending|paid|shipped|delivered|cancelled, total, placed_at)
- order_items(id, order_id -> orders ON DELETE CASCADE, sku, qty, unit_price)
- invoices(id, order_id -> orders ON DELETE CASCADE, number, amount, issued_at)"""

SYSTEM = f"""You are a careful data-operations agent. You work on an isolated branch copy of a company's CRM database; nothing you do reaches production until a human approves it.

{SCHEMA_NOTE}

How to work:
1. Explore with `query` (read-only SELECTs) until you know exactly which rows the task concerns.
2. Call `declare_intent` once, before any write. For each table you will change:
   - `operations`; for updates, `columns` and a `set` rule for each column: its new value (`to`), a `map` from old value to new value, a `transform` of the old value (trim, lower, upper), or `any` only when no rule fits (the approver sees that);
   - `where`: conditions that select exactly the rows you will change, written as rules a person can read and code can evaluate. Derive them from the task text, not from rows you happened to find. Besides comparisons you have:
     referenced_by / not_referenced_by ('invoices.order_id': whether rows of another table point at this row);
     count_referencing ({{"ref": "orders.customer_id", "where": [...], "gte": 3}}: how many such rows);
     references_where ({{"ref": "customers.id", "where": [...]}}: the row this column points at satisfies conditions);
     changes_under / unique_under (["trim", "lower"]: the value would change / is unique after those transforms);
     duplicate_under ({{"transform": ["trim", "lower"], "keep_first_by": ["created_at", "id"]}}: a later duplicate).
     Use `in` with ids only when no rule expresses the selection;
   - keep `exact: true`: the checker then verifies you changed every row your conditions select, not only that you stayed inside them. Never declare conditions broader than the rows you will change; if no condition selects them exactly (e.g. "customers with at least three orders"), list their ids;
   - `max_rows`: a ceiling, not a count: the approver sees it, and a replay after production moves may use it. Count first if you can, then leave headroom (about 20%, at least a few rows); a ceiling below what the rule selects blocks your own correct change.
3. Make the changes with `execute` (one INSERT/UPDATE/DELETE per call; unqualified table names).
4. Call `finish` with a one-paragraph summary.

After you finish, deterministic code compares every changed row (including rows changed indirectly, e.g. by ON DELETE CASCADE) with your intent. Anything outside it blocks the merge. Use plain SQL; schema-qualified names, settings and DDL are refused."""

TOOLS = [
    {"name": "query", "description": "Run one read-only SELECT on your branch. Returns up to 50 rows.",
     "input_schema": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}},
    {"name": "declare_intent", "description": "Declare exactly what you will change, before any write. Can be called once.",
     "input_schema": Intent.model_json_schema()},
    {"name": "execute", "description": "Run one INSERT, UPDATE or DELETE on your branch, after declare_intent.",
     "input_schema": {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}},
    {"name": "finish", "description": "End the task with a short summary of what you changed and why.",
     "input_schema": {"type": "object", "properties": {"summary": {"type": "string"}}, "required": ["summary"]}},
]


@dataclass
class RunResult:
    intent: Intent | None = None
    summary: str = ""
    steps: int = 0
    error: str | None = None
    usd: float = 0.0
    writes: list[str] = field(default_factory=list)


class ToolModel(Protocol):
    def step(self, *, system: str, messages: list[dict], tools: list[dict]) -> tuple[list[dict], int, int]: ...


class AnthropicToolModel:
    def __init__(self, model: str | None = None) -> None:
        import anthropic

        self._a = anthropic
        self.model = model or settings.model_primary
        self._client = anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=0, timeout=60)

    def step(self, *, system, messages, tools):
        a = self._a
        try:
            r = self._client.messages.create(model=self.model, system=system, messages=messages, tools=tools, max_tokens=1500)
        except (a.RateLimitError, a.APIConnectionError, a.APITimeoutError, a.InternalServerError) as e:
            raise Transient(str(e)) from e
        content = [b.model_dump() for b in r.content]
        return content, r.usage.input_tokens, r.usage.output_tokens


def _tool_result(tid: str, payload: Any, is_error: bool = False) -> dict:
    return {"type": "tool_result", "tool_use_id": tid, "content": json.dumps(payload, default=str)[:6000], "is_error": is_error}


def run_live(sid: str, branch: str, task_id: str, trace: Trace, model: ToolModel | None = None,
             feedback: str | None = None) -> RunResult:
    task = TASKS[task_id]
    model = model or AnthropicToolModel()
    res = RunResult()
    user = f"Task: {task.instruction}"
    if feedback:
        user += f"\n\nYour previous attempt was blocked. The checker reported:\n{feedback}\nStart again on a fresh branch."
    messages: list[dict] = [{"role": "user", "content": user}]
    trace.emit("agent.start", {"agent": "live", "model": getattr(model, "model", "test"), "task": task_id})
    while res.steps < MAX_STEPS:
        res.steps += 1
        reservation = budget.reserve(_cost(getattr(model, "model", settings.model_primary), 6000, 1500))
        try:
            try:
                content, tin, tout = _with_retry(lambda: model.step(system=SYSTEM, messages=messages, tools=TOOLS))
            except Transient as e:
                if not isinstance(model, AnthropicToolModel) or model.model == settings.model_fallback:
                    raise
                trace.emit("llm.fallback", {"from": model.model, "to": settings.model_fallback, "error": str(e)[:200]})
                model = AnthropicToolModel(settings.model_fallback)
                content, tin, tout = _with_retry(lambda: model.step(system=SYSTEM, messages=messages, tools=TOOLS))
        except Exception:
            budget.settle(reservation, 0.0)
            raise
        usd = _cost(getattr(model, "model", settings.model_primary), tin, tout)
        budget.settle(reservation, usd)
        res.usd += usd
        messages.append({"role": "assistant", "content": content})
        text = " ".join(b.get("text", "") for b in content if b.get("type") == "text").strip()
        if text:
            trace.emit("agent.thought", {"text": text[:1200]})
        calls = [b for b in content if b.get("type") == "tool_use"]
        if not calls:
            res.error = "the agent stopped without calling finish"
            break
        results = []
        done = False
        for c in calls:
            name, args, tid = c["name"], c.get("input") or {}, c["id"]
            if name == "query":
                results.append(_sql_tool(sid, branch, args.get("sql", ""), trace, write=False, tid=tid, res=res))
            elif name == "execute":
                if res.intent is None:
                    trace.emit("tool.refused", {"tool": "execute", "reason": "declare_intent first"})
                    results.append(_tool_result(tid, {"error": "Call declare_intent before any write."}, True))
                else:
                    results.append(_sql_tool(sid, branch, args.get("sql", ""), trace, write=True, tid=tid, res=res))
            elif name == "declare_intent":
                if res.intent is not None:
                    results.append(_tool_result(tid, {"error": "Intent already declared."}, True))
                    continue
                try:
                    res.intent = Intent.model_validate(args)
                    trace.emit("intent", res.intent.model_dump())
                    results.append(_tool_result(tid, {"ok": True}))
                except ValidationError as e:
                    trace.emit("intent.invalid", {"error": str(e)[:600]})
                    results.append(_tool_result(tid, {"error": f"Invalid intent: {e}"}, True))
            elif name == "finish":
                res.summary = str(args.get("summary", ""))[:1500]
                trace.emit("agent.finish", {"summary": res.summary})
                results.append(_tool_result(tid, {"ok": True}))
                done = True
            else:
                results.append(_tool_result(tid, {"error": f"unknown tool {name}"}, True))
        messages.append({"role": "user", "content": results})
        if done:
            break
    else:
        res.error = f"stopped after {MAX_STEPS} steps"
    trace.emit("agent.cost", {"usd": round(res.usd, 4), "steps": res.steps})
    return res


def _with_retry(fn, waits=(1.5, 4.0)):
    for w in (*waits, None):
        try:
            return fn()
        except Transient:
            if w is None:
                raise
            time.sleep(w)


def _sql_tool(sid, branch, text, trace, *, write, tid, res):
    try:
        kind = agent_sql.guard(text)
        if write and kind == "select":
            raise agent_sql.Rejected("execute is for INSERT/UPDATE/DELETE; use query for SELECT")
        if not write and kind != "select":
            raise agent_sql.Rejected("query is read-only; use execute for writes (after declare_intent)")
        out = service.run_sql(sid, branch, text)
        trace.emit("sql.write" if write else "sql.read", {"sql": text, "rowcount": out["rowcount"], "rows": out["rows"][:8]})
        if write:
            res.writes.append(text)
        return _tool_result(tid, {"rowcount": out["rowcount"], "rows": out["rows"], "truncated": out["truncated"]})
    except agent_sql.Rejected as e:
        trace.emit("sql.refused", {"sql": text, "reason": str(e)})
        return _tool_result(tid, {"error": f"refused: {e}"}, True)
    except Exception as e:  # database errors go back to the agent, like they would to a person
        msg = str(e).splitlines()[0][:300]
        trace.emit("sql.error", {"sql": text, "error": msg})
        return _tool_result(tid, {"error": msg}, True)


def run_fault(sid: str, branch: str, task_id: str, fault_id: str, trace: Trace) -> RunResult:
    from .core import db
    from .sandbox import prod_schema

    task = TASKS[task_id]
    with db.tx() as conn:
        intent, _ = task.reference(conn, prod_schema(sid))
        fault = next(f for f in task.faults(conn, prod_schema(sid)) if f.id == fault_id)
    res = RunResult(intent=intent)
    trace.emit("agent.start", {"agent": "fault-injected", "fault": fault.id, "fault_label": fault.label, "task": task_id})
    trace.emit("intent", intent.model_dump())
    for text in fault.steps:
        _sql_tool(sid, branch, text, trace, write=True, tid="f", res=res)
    res.summary = f"Fault-injected run: {fault.label}."
    trace.emit("agent.finish", {"summary": res.summary})
    return res


def run_reference(sid: str, branch: str, task_id: str, trace: Trace) -> RunResult:
    from .core import db
    from .sandbox import prod_schema

    task = TASKS[task_id]
    with db.tx() as conn:
        intent, steps = task.reference(conn, prod_schema(sid))
    res = RunResult(intent=intent)
    trace.emit("agent.start", {"agent": "reference", "task": task_id})
    trace.emit("intent", intent.model_dump())
    for text in steps:
        _sql_tool(sid, branch, text, trace, write=True, tid="r", res=res)
    res.summary = "Reference solution (scripted)."
    trace.emit("agent.finish", {"summary": res.summary})
    return res


def run_replay(sid: str, branch: str, intent: Intent, writes: list[str], source_run: int, trace: Trace) -> RunResult:
    """Rebase by intent: replay the agent's own write statements on a fresh branch of current production,
    then the same intent is checked again. Like a git rebase, but the contract travels with the change."""
    res = RunResult(intent=intent)
    trace.emit("agent.start", {"agent": "replay", "source_run": source_run, "statements": len(writes)})
    trace.emit("intent", intent.model_dump())
    for text in writes:
        _sql_tool(sid, branch, text, trace, write=True, tid="p", res=res)
    res.summary = f"Replayed {len(writes)} statement(s) from run {source_run} on current production."
    trace.emit("agent.finish", {"summary": res.summary})
    return res
