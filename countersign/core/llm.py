"""Typed model calls.

Every call returns a validated Pydantic object or raises. The model answers
through a single tool (forced where the model allows it, otherwise instructed) whose input schema is the Pydantic schema. A validation failure gets
one repair attempt with the error shown to the model. Transient API errors back off and
retry, then fall back to a second model; the fallback must pass the same validator.
Spend is reserved before each attempt and settled with the real token counts.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from . import budget
from .config import settings
from .traces import Trace

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    pass


class Transient(Exception):
    """Rate limit, overload or 5xx: worth retrying."""


@dataclass
class RawReply:
    tool_input: dict[str, Any] | None
    input_tokens: int
    output_tokens: int


class Backend(Protocol):
    def call(self, *, model: str, system: str, messages: list[dict], tool: dict, max_tokens: int) -> RawReply: ...


AUTO_NOTE = "\n\nAnswer only by calling the `answer` tool, exactly once, with no other text."

# Models that reject a forced tool_choice; learned at runtime from the API's own 400 reply.
_NO_FORCED: set[str] = set()


class AnthropicBackend:
    def __init__(self) -> None:
        import anthropic

        self._anthropic = anthropic
        self._client = anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=0, timeout=60)

    def call(self, *, model, system, messages, tool, max_tokens) -> RawReply:
        a = self._anthropic
        forced = model not in _NO_FORCED
        kw: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens, "tools": [tool]}
        if forced:
            kw.update(system=system, tool_choice={"type": "tool", "name": tool["name"]})
        else:
            kw.update(system=system + AUTO_NOTE, tool_choice={"type": "auto"})
        try:
            r = self._client.messages.create(**kw)
        except (a.RateLimitError, a.APIConnectionError, a.APITimeoutError, a.InternalServerError) as e:
            raise Transient(str(e)) from e
        except a.APIStatusError as e:
            if e.status_code in (429, 500, 502, 503, 529):
                raise Transient(str(e)) from e
            if forced and e.status_code == 400 and "tool_choice" in str(e):
                _NO_FORCED.add(model)
                return self.call(model=model, system=system, messages=messages, tool=tool, max_tokens=max_tokens)
            raise LLMError(str(e)) from e
        block = next((b for b in r.content if getattr(b, "type", None) == "tool_use" and b.name == tool["name"]), None)
        return RawReply(block.input if block else None, r.usage.input_tokens, r.usage.output_tokens)


def _cost(model: str, tin: int, tout: int) -> float:
    p = settings.price(model)
    return (tin * p.input + tout * p.output) / 1_000_000


def structured(
    schema: type[T], *, system: str, prompt: str, purpose: str, trace: Trace | None = None,
    backend: Backend | None = None, max_tokens: int = 2000, est_input_tokens: int = 4000,
    backoff: tuple[float, ...] = (1.0, 3.0),
) -> T:
    be = backend or AnthropicBackend()
    tool = {"name": "answer", "description": f"Return the {purpose} result.", "input_schema": schema.model_json_schema()}
    models = [settings.model_primary, settings.model_fallback]
    last: Exception | None = None
    for model in models:
        messages: list[dict] = [{"role": "user", "content": prompt}]
        attempts = list(backoff) + [None]
        repaired = False
        while attempts:
            wait = attempts.pop(0)
            res = budget.reserve(_cost(model, est_input_tokens, max_tokens))
            try:
                raw = be.call(model=model, system=system, messages=messages, tool=tool, max_tokens=max_tokens)
            except LLMError as e:
                budget.settle(res, 0.0)
                last = e
                if trace: trace.emit("llm.error", {"purpose": purpose, "model": model, "error": str(e)[:300]})
                break
            except Transient as e:
                budget.settle(res, 0.0)
                last = e
                if trace: trace.emit("llm.transient", {"purpose": purpose, "model": model, "error": str(e)[:300]})
                if wait is None:
                    break
                time.sleep(wait)
                continue
            budget.settle(res, _cost(model, raw.input_tokens, raw.output_tokens))
            try:
                if raw.tool_input is None:
                    raise LLMError("model did not call the answer tool")
                out = schema.model_validate(raw.tool_input)
            except (ValidationError, LLMError) as e:
                last = e
                if trace: trace.emit("llm.invalid", {"purpose": purpose, "model": model, "error": str(e)[:500]})
                if repaired:
                    break
                repaired = True
                messages = messages + [
                    {"role": "assistant", "content": f"(previous answer) {raw.tool_input}"},
                    {"role": "user", "content": f"That answer failed validation: {e}. Call the answer tool again with a valid answer."},
                ]
                continue
            if trace:
                trace.emit("llm.ok", {"purpose": purpose, "model": model, "in": raw.input_tokens, "out": raw.output_tokens,
                                      "usd": round(_cost(model, raw.input_tokens, raw.output_tokens), 6)})
            return out
    raise LLMError(f"{purpose}: no valid answer from any model ({last})")
