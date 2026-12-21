"""Claude reads an e-mail with coachbox's own MCP tools, on a simulated Claude API: the request,
the tool calls run by the SDK's tool runner, the errors and the usage line."""

import json
import logging
import re
from datetime import date
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fake_claude import FakeClaude, call, calls, error, message, report, saving
from mcp.server.mcpserver import MCPServer

from coachbox.claude import Claude, ClaudeUnavailableError
from coachbox.coach import Report
from coachbox.server import build
from coachbox.service import Outcome, State
from coachbox.tempo import Tempo

TODAY = date(2026, 11, 20)
MODEL = "claude-sonnet-5-5"
FOOTING: dict[str, Any] = {
    "kind": "training",
    "title": "Footing",
    "day": "2026-11-24",
    "week": None,
    "start_time": None,
    "duration_minutes": 45,
    "blocks": [],
    "notes": "Footing 45'",
}


class Planning:
    """Tempo's API, simulated: the calls received."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.calls.append((request.url.path, json.loads(request.content)))
        return httpx2.Response(200, json={"ok": True, "result": {"outcome": "created"}})

    def write(self, work: Any) -> Outcome:
        with httpx2.Client(base_url="http://tempo", transport=httpx2.MockTransport(self)) as http:
            result: Outcome = work(Tempo(http, "flexible"), TODAY)
            return result


def reader(tmp_path: Path, *answers: httpx2.Response | Exception) -> tuple[Claude, FakeClaude]:
    api = FakeClaude()
    api.answers += answers
    return Claude(api.client, MODEL), api


def tools(tmp_path: Path, planning: Planning | None = None) -> MCPServer:
    """The tools Claude reads with (those of a conversation: every right)."""
    return build(tmp_path / "state.json", (planning or Planning()).write)


def test_claude_acts_with_coachbox_s_own_tools_then_reports(tmp_path: Path) -> None:
    planning = Planning()
    api = FakeClaude()
    api.answers += [calls(call("coach_sessions")), calls(saving(FOOTING)), report("Côtes")]
    claude = Claude(api.client, MODEL)

    assert claude.read(
        Report, "Lis l'e-mail.", "E-mail:\nFooting mardi", tools(tmp_path, planning)
    ) == Report(unclear=["Côtes"])
    (ref,) = State.load(tmp_path / "state.json").sessions  # saved by the tool, sent at once
    assert [(path, body["external_id"]) for path, body in planning.calls] == [
        ("/v1/operations/create_event", ref)
    ]
    first, second, third = api.asked
    assert first["model"] == MODEL and first["system"] == "Lis l'e-mail."
    assert first["messages"] == [{"role": "user", "content": "E-mail:\nFooting mardi"}]
    # The tools of the e-mail pass: those of Lia and claude.ai, strict, but no pass in a pass.
    assert sorted(t["name"] for t in first["tools"]) == [
        "coach_sessions",
        "delete_session",
        "save_session",
    ]
    assert all(
        t["strict"] and t["input_schema"]["additionalProperties"] is False for t in first["tools"]
    )
    assert first["output_config"]["effort"] == "medium"
    assert first["output_config"]["format"]["schema"]["required"] == ["unclear"]
    assert first["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in api.betas[0]
    assert first["cache_control"] == {"type": "ephemeral"} and "thread" not in first
    assert all(asked["tools"] == first["tools"] for asked in (second, third))
    (result,) = third["messages"][-1]["content"]
    assert result["type"] == "tool_result" and "is_error" not in result
    assert json.loads(result["content"][0]["text"])["id"] == ref


def test_a_refused_call_goes_back_to_claude_which_goes_on(tmp_path: Path) -> None:
    claude, api = reader(tmp_path, calls(call("delete_session", id="m9#1")), report())
    assert claude.read(Report, "Lis.", "E-mail", tools(tmp_path)) == Report(unclear=[])
    (result,) = api.asked[1]["messages"][-1]["content"]
    assert result["is_error"] is True and "inconnue" in result["content"][0]["text"]


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (error(401, "authentication_error"), "accès à l'API Claude refusé (clé)"),
        (error(403, "permission_error"), "accès à l'API Claude refusé (clé)"),
        (error(402, "billing_error"), "crédit ou plafond de l'API Claude épuisé"),
        (
            error(429, "rate_limit_error", "enforced_spend_limit_reached"),
            "crédit ou plafond de l'API Claude épuisé",
        ),
        (error(429, "rate_limit_error"), "limite de l'API Claude atteinte"),
        (error(529, "overloaded_error"), "erreur de l'API Claude 529"),
        (httpx2.ConnectError("down"), "API Claude injoignable"),
        (message(stop="refusal"), "refus de Claude"),
        (
            message({"type": "thinking", "thinking": "", "signature": "s"}, stop="max_tokens"),
            "réponse coupée",
        ),
        (message({"type": "text", "text": "Fini."}), "réponse hors du schéma"),
        (message({"type": "text", "text": '{"unclear": "Côtes"}'}), "réponse hors du schéma"),
        (message(), "aucune réponse finale"),
    ],
)
def test_without_a_usable_answer_claude_is_unavailable(
    tmp_path: Path, answer: httpx2.Response | Exception, reason: str
) -> None:
    claude, _ = reader(tmp_path, answer)
    with pytest.raises(ClaudeUnavailableError, match=f"^{re.escape(reason)}$"):
        claude.read(Report, "Lis.", "E-mail", tools(tmp_path))


def test_an_e_mail_read_for_too_long_is_given_up(tmp_path: Path) -> None:
    # The pass holds the lock of the changes while Claude reads: one e-mail never holds it long.
    api = FakeClaude()
    api.answers += [report()]
    claude = Claude(api.client, MODEL, read_seconds=0)  # the words: tests/test_french.py
    with pytest.raises(ClaudeUnavailableError, match=r"^lecture de plus de "):
        claude.read(Report, "Lis.", "E-mail", tools(tmp_path))
    assert api.asked == []


def test_claude_is_asked_at_most_20_times_per_e_mail(tmp_path: Path) -> None:
    # Each call is billed, and an e-mail that fails is read again at each pass for 14 days.
    turns = [calls(call("coach_sessions")) for _ in range(20)]
    claude, api = reader(tmp_path, *turns, report())
    with pytest.raises(ClaudeUnavailableError, match=r"^réponse coupée$"):
        claude.read(Report, "Lis.", "E-mail", tools(tmp_path))
    assert len(api.asked) == 20


def test_the_claude_settings_reach_the_api(tmp_path: Path) -> None:
    api = FakeClaude()
    api.answers += [calls(call("coach_sessions")), calls(call("coach_sessions")), report()]
    claude = Claude(api.client, MODEL, effort="high", max_tokens=8000, turns=2)
    with pytest.raises(ClaudeUnavailableError, match=r"^réponse coupée$"):
        claude.read(Report, "Lis.", "E-mail", tools(tmp_path))
    assert len(api.asked) == 2
    assert api.asked[0]["output_config"]["effort"] == "high"
    assert api.asked[0]["max_tokens"] == 8000


def test_one_usage_line_per_call_without_the_e_mail(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    claude, _ = reader(tmp_path, calls(saving(FOOTING)), report())
    with caplog.at_level(logging.INFO):
        claude.read(Report, "Lis.", "E-mail secret : Footing mardi", tools(tmp_path))
    lines = [r.getMessage() for r in caplog.records if r.name == "coachbox.claude"]
    assert len(lines) == 2
    assert all(
        re.fullmatch(
            r"llm usage purpose=coach_mail model=claude-sonnet-5-5 latency_ms=\d+ prompt=5 "
            r"cached=100 written=0 output=7",
            line,
        )
        for line in lines
    )
    assert "secret" not in caplog.text and "Footing" not in caplog.text
