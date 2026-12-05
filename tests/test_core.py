import threading
import pytest
from pydantic import BaseModel, Field

from countersign.core import budget, llm
from countersign.core.traces import Trace, read


def test_budget_cap_is_never_exceeded_under_concurrency():
    ok, refused = [], []
    def worker():
        try:
            ok.append(budget.reserve(0.30, cap=3.0))
        except budget.BudgetExhausted:
            refused.append(1)
    threads = [threading.Thread(target=worker) for _ in range(25)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert len(ok) == 10 and len(refused) == 15


def test_settle_releases_unused_reservation():
    r = budget.reserve(1.0, cap=1.0)
    budget.settle(r, 0.25)
    budget.reserve(0.75, cap=1.0)  # fits exactly after settling
    with pytest.raises(budget.BudgetExhausted):
        budget.reserve(0.01, cap=1.0)


def test_rate_limit_per_visitor():
    for _ in range(3):
        budget.check_rate("1.2.3.4", limit=3)
    with pytest.raises(budget.RateLimited):
        budget.check_rate("1.2.3.4", limit=3)
    budget.check_rate("5.6.7.8", limit=3)  # other visitors unaffected


class Verdict(BaseModel):
    decision: str = Field(pattern="^(pass|block)$")
    reason: str


class FakeBackend:
    def __init__(self, script):
        self.script, self.calls = list(script), []
    def call(self, *, model, system, messages, tool, max_tokens):
        self.calls.append(model)
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return llm.RawReply(step, 100, 50)


def test_invalid_output_gets_one_repair_attempt():
    be = FakeBackend([{"decision": "maybe", "reason": "x"}, {"decision": "block", "reason": "deletes 1,206 rows"}])
    t = Trace()
    out = llm.structured(Verdict, system="s", prompt="p", purpose="review", backend=be, trace=t, backoff=(0, 0))
    assert out.decision == "block"
    assert [e["kind"] for e in read(t.run_id)] == ["llm.invalid", "llm.ok"]


def test_fallback_model_must_pass_same_validation():
    be = FakeBackend([llm.Transient("529"), llm.Transient("529"), llm.Transient("529"),
                      {"decision": "nope", "reason": ""}, {"decision": "still no", "reason": ""}])
    with pytest.raises(llm.LLMError):
        llm.structured(Verdict, system="s", prompt="p", purpose="review", backend=be, backoff=(0, 0))
    assert be.calls[-1] == llm.settings.model_fallback


def test_transient_errors_retry_then_succeed():
    be = FakeBackend([llm.Transient("429"), {"decision": "pass", "reason": "within intent"}])
    assert llm.structured(Verdict, system="s", prompt="p", purpose="review", backend=be, backoff=(0, 0)).decision == "pass"
