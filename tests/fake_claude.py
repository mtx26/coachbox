"""The Claude API, simulated: scripted answers (tool calls replayed, a final report), the
requests kept. Anthropic's SDK runs against it as against the API: no network, no key."""

import itertools
import json
from typing import Any

import httpx2
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient

_ids = itertools.count(1)


def message(*content: dict[str, Any], stop: str = "end_turn") -> httpx2.Response:
    body = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": list(content),
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": {"input_tokens": 5, "output_tokens": 7, "cache_read_input_tokens": 100},
    }
    return httpx2.Response(200, json=body)


def call(name: str, **arguments: Any) -> dict[str, Any]:
    """A call of the MCP tool ``name``."""
    return {"type": "tool_use", "id": f"toolu_{next(_ids)}", "name": name, "input": arguments}


def saving(session: dict[str, Any], id: str | None = None) -> dict[str, Any]:
    return call("save_session", session=session, **({} if id is None else {"id": id}))


def calls(*blocks: dict[str, Any]) -> httpx2.Response:
    """One turn of Claude: these tool calls (run in turn, their results sent back)."""
    return message(*blocks, stop="tool_use")


def report(*unclear: str) -> httpx2.Response:
    """Claude's final answer: the sessions it could not save for want of a clear day."""
    return message({"type": "text", "text": json.dumps({"unclear": list(unclear)})})


def error(status: int, kind: str, code: str | None = None) -> httpx2.Response:
    detail = {"type": kind, "message": "non"} | ({"details": {"error_code": code}} if code else {})
    return httpx2.Response(status, json={"type": "error", "error": detail})


class FakeClaude:
    """Gives ``answers`` in turn (an exception is raised, as a network failure); keeps each
    request's body and beta header."""

    def __init__(self) -> None:
        self.answers: list[httpx2.Response | Exception] = []
        self.asked: list[dict[str, Any]] = []
        self.betas: list[str] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.asked.append(json.loads(request.content))
        self.betas.append(request.headers.get("anthropic-beta", ""))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def client(self) -> AsyncAnthropic:
        transport = httpx2.MockTransport(self)
        return AsyncAnthropic(
            api_key="k", max_retries=0, http_client=DefaultAsyncHttpxClient(transport=transport)
        )
