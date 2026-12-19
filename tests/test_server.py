"""The MCP server for Lia and claude.ai, in process (no network): the coach's sessions and a
pass on request, each client with its own token."""

import json
import socket
import threading
import time
from collections.abc import Mapping, MutableMapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from coachbox.__main__ import Settings
from coachbox.coach import Session
from coachbox.server import Health, app, build
from coachbox.service import Sent, State

TOKEN = "T" * 32
CLAUDE = "C" * 32
TOKENS = {"lia": TOKEN, "claude": CLAUDE}


def session(title: str, day: date | None, week: date | None = None) -> Session:
    return Session(
        kind="training",
        title=title,
        day=day,
        week=week,
        start_time=None,
        duration_minutes=60,
        notes="",
        replaces=None,
    )


def saved(path: Path) -> State:
    state = State(
        read=["<m1>"],
        sessions={
            "<m1>#2": session("Fractionné", date(2026, 11, 26)),
            "<m1>#1": session("Footing", date(2026, 11, 24)),
        },
        sent={"<m1>#1": Sent(element={"title": "Footing"}, known=True)},
    )
    state.save(path)
    return state


async def call(path: Path, run_pass: Any, tool: str) -> Any:
    async with Client(build(path, run_pass)) as client:
        return await client.call_tool(tool, {})


def test_the_coach_s_sessions_by_day_with_whether_the_planning_has_them(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    saved(path)
    result = anyio.run(call, path, lambda: None, "coach_sessions")
    listed = result.structured_content["sessions"]
    assert [(s["id"], s["title"], s["day"], s["in_planning"]) for s in listed] == [
        ("<m1>#1", "Footing", "2026-11-24", True),
        ("<m1>#2", "Fractionné", "2026-11-26", False),
    ]
    assert "replaces" not in listed[0]


def test_check_mail_runs_a_pass_and_says_when_the_planning_changed(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    state = saved(path)
    passes: list[int] = []

    def run_pass() -> None:  # a new e-mail read, its session sent to Tempo
        passes.append(1)
        state.read.append("<m2>")
        state.sessions["<m2>#1"] = session("Sortie longue", None, week=date(2026, 11, 23))
        state.sent["<m2>#1"] = Sent(element={"title": "Sortie longue"}, known=True)
        state.save(path)

    result = anyio.run(call, path, run_pass, "check_mail")
    assert passes == [1]
    assert result.structured_content["new_emails"] == 1
    assert len(result.structured_content["sessions"]) == 3
    assert result.meta["lia/changed"] is True

    again = anyio.run(call, path, lambda: None, "check_mail")  # nothing new
    assert again.structured_content["new_emails"] == 0
    assert again.meta["lia/changed"] is False


def served(path: Path, tokens: Mapping[str, str] = TOKENS, health: Health | None = None) -> Any:
    return app(build(path, lambda: None), tokens, health or Health(), timedelta(minutes=30))


def ask(
    guarded: Any, path: str, authorization: str | None, method: str = "POST"
) -> list[MutableMapping[str, Any]]:
    """The messages the app sends back for one request."""
    headers = [(b"authorization", authorization.encode())] if authorization else []
    scope = {"type": "http", "method": method, "path": path, "headers": headers}
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    anyio.run(guarded, scope, receive, send)
    return sent


def test_only_a_client_s_token_opens_the_server(tmp_path: Path) -> None:
    guarded = served(tmp_path / "state.json")
    for authorization in (None, "Bearer wrong", CLAUDE, f"Bearer {TOKEN}{CLAUDE}", "Bearer "):
        assert ask(guarded, "/mcp", authorization)[0]["status"] == 401
    without = served(tmp_path / "state.json", tokens={})
    for authorization in ("Bearer ", f"Bearer {TOKEN}"):
        assert ask(without, "/mcp", authorization)[0]["status"] == 401


def test_settings_refuse_one_token_for_lia_and_claude(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("imap_host", "imap_user", "imap_password", "sender", "authserv_id"):
        monkeypatch.setenv(f"COACHBOX_{name.upper()}", "x")
    monkeypatch.setenv("COACHBOX_TEMPO_URL", "http://api:8000")
    monkeypatch.setenv("COACHBOX_TEMPO_TOKEN", "t" * 32)
    monkeypatch.setenv("COACHBOX_VERTEX_PROJECT_ID", "project")
    assert Settings().claude_token is None  # both optional
    monkeypatch.setenv("COACHBOX_LIA_TOKEN", TOKEN)
    monkeypatch.setenv("COACHBOX_CLAUDE_TOKEN", CLAUDE)
    Settings()
    monkeypatch.setenv("COACHBOX_CLAUDE_TOKEN", f"{TOKEN}\n")
    with pytest.raises(ValidationError, match="must differ"):
        Settings()


def test_health_without_a_token_says_what_kept_the_last_pass_from_going_through(
    tmp_path: Path,
) -> None:
    health = Health()
    guarded = served(tmp_path / "state.json", health=health)
    sent = ask(guarded, "/health", None, "GET")
    assert sent[0]["status"] == 200
    assert json.loads(sent[1]["body"]) == {"status": "ok", "problem": None}
    health.failure = "Le planning est injoignable (Tempo: HTTP 503)."
    sent = ask(guarded, "/health", None, "GET")
    assert sent[0]["status"] == 503
    assert json.loads(sent[1]["body"])["problem"] == health.failure
    health.failure = None
    health.finished = datetime.now(UTC) - timedelta(hours=2)  # the passes stopped
    assert ask(guarded, "/health", None, "GET")[0]["status"] == 503


def test_lia_and_claude_reach_the_server_over_http_with_their_tokens(tmp_path: Path) -> None:
    """As in the stack: uvicorn, Streamable HTTP, each client's bearer token, another host
    name."""
    path = tmp_path / "state.json"
    saved(path)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = uvicorn.Config(served(path), port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run)
    thread.start()
    try:
        while not server.started:
            time.sleep(0.05)

        async def listed(token: str) -> list[str]:
            headers = {"Authorization": f"Bearer {token}", "Host": f"coachbox:{port}"}
            async with (
                httpx2.AsyncClient(headers=headers) as http,
                Client(
                    streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http)
                ) as client,
            ):
                return [tool.name for tool in (await client.list_tools()).tools]

        for token in (TOKEN, CLAUDE):
            assert sorted(anyio.run(listed, token)) == ["check_mail", "coach_sessions"]
    finally:
        server.should_exit = True
        thread.join()
