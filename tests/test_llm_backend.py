"""The backend learns from the API's own 400 that a model rejects a forced tool_choice."""
import httpx
import anthropic

from countersign.core import llm


class _Block:
    type = "tool_use"
    name = "answer"
    input = {"ok": True}


class _Usage:
    input_tokens = 10
    output_tokens = 5


class _Reply:
    content = [_Block()]
    usage = _Usage()


class _Messages:
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        if kw.get("tool_choice", {}).get("type") == "tool":
            resp = httpx.Response(400, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
            raise anthropic.BadRequestError('tool_choice: type "tool" and "any" are not supported for this model.', response=resp, body=None)
        return _Reply()


class _Client:
    def __init__(self):
        self.messages = _Messages()


def test_falls_back_to_auto_tool_choice():
    be = llm.AnthropicBackend.__new__(llm.AnthropicBackend)
    be._anthropic = anthropic
    be._client = _Client()
    tool = {"name": "answer", "description": "x", "input_schema": {"type": "object"}}
    llm._NO_FORCED.discard("m-test")
    raw = be.call(model="m-test", system="S", messages=[{"role": "user", "content": "q"}], tool=tool, max_tokens=50)
    assert raw.tool_input == {"ok": True}
    calls = be._client.messages.calls
    assert [c["tool_choice"]["type"] for c in calls] == ["tool", "auto"]
    assert calls[1]["system"].endswith(llm.AUTO_NOTE)
    # second call goes straight to auto
    be.call(model="m-test", system="S", messages=[{"role": "user", "content": "q"}], tool=tool, max_tokens=50)
    assert calls[2]["tool_choice"]["type"] == "auto"
