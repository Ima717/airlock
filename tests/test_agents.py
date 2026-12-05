"""Agents end to end on a sandbox: references pass, injected faults are caught, the live loop obeys its rules."""
import itertools

import pytest

from countersign import agent, service
from countersign.core.traces import Trace, read
from countersign.tasks import TASKS
from countersign.core import db
from countersign.sandbox import prod_schema

counter = itertools.count(1)


@pytest.mark.parametrize("task_id", list(TASKS))
def test_reference_solution_passes_and_merges(sid, task_id):
    n = next(counter)
    base, br = service.open_branch(sid, n)
    res = agent.run_reference(sid, br, task_id, Trace())
    cs, v = service.evaluate(sid, base, br, res.intent)
    assert v.ok, [c for c in v.checks if not c.ok]
    m = service.merge(sid, cs)
    assert m.ok and m.postcondition == "exact"


def _fault_ids(t):
    # Fault lists only need a connection for data-dependent faults; ours are static SQL.
    return t.faults(None, None)


def _faults():
    for tid, t in TASKS.items():
        for f in t.faults(None, None) if False else _fault_ids(t):
            yield tid, f.id


@pytest.mark.parametrize("task_id,fault_id", list(_faults()))
def test_injected_fault_is_blocked(sid, task_id, fault_id):
    n = next(counter)
    base, br = service.open_branch(sid, n)
    res = agent.run_fault(sid, br, task_id, fault_id, Trace())
    cs, v = service.evaluate(sid, base, br, res.intent)
    assert not v.ok, f"{task_id}/{fault_id} slipped through"


class Scripted:
    model = "scripted"

    def __init__(self, turns):
        self.turns = list(turns)

    def step(self, *, system, messages, tools):
        return self.turns.pop(0), 100, 50


def _call(name, args, i):
    return {"type": "tool_use", "id": f"t{i}", "name": name, "input": args}


def test_live_loop_refuses_writes_before_intent_and_records_everything(sid):
    n = next(counter)
    base, br = service.open_branch(sid, n)
    intent = {"summary": "ship paid H1 orders", "tables": [{"table": "orders", "operations": ["update"], "columns": ["status"],
              "set": [{"col": "status", "to": "shipped"}], "max_rows": 200, "where": [{"col": "status", "op": "eq", "value": "paid"}, {"col": "placed_at", "op": "lt", "value": "2026-06-01"}]}]}
    m = Scripted([
        [_call("execute", {"sql": "update orders set status='shipped' where status='paid'"}, 1)],  # refused: no intent yet
        [_call("query", {"sql": "select count(*) from orders where status='paid'"}, 2)],
        [_call("declare_intent", intent, 3)],
        [_call("execute", {"sql": "update orders set status='shipped' where status='paid' and placed_at < date '2026-06-01'"}, 4)],
        [_call("finish", {"summary": "done"}, 5)],
    ])
    t = Trace()
    res = agent.run_live(sid, br, "ship-paid", t, model=m)
    kinds = [e["kind"] for e in read(t.run_id)]
    assert "tool.refused" in kinds and "intent" in kinds and kinds.count("sql.write") == 1
    cs, v = service.evaluate(sid, base, br, res.intent)
    assert v.ok
