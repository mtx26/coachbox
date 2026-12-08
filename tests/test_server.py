"""The MCP server for Lia, in process (no network): the coach's sessions and a pass on request."""

import json
import socket
import threading
import time
from collections.abc import MutableMapping
from datetime import date
from pathlib import Path
from typing import Any

import anyio
import httpx2
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from coachbox.coach import Session
from coachbox.server import app, build
from coachbox.service import Sent, State

TOKEN = "T" * 32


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


HA_TOKEN = "H" * 32


def served(path: Path, lia: str | None = TOKEN, ha: str | None = HA_TOKEN) -> Any:
    return app(build(path, lambda: None), path, lia, ha)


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


def test_only_lia_s_token_opens_the_server(tmp_path: Path) -> None:
    guarded = served(tmp_path / "state.json")
    for authorization in (None, "Bearer wrong", f"Bearer {HA_TOKEN}"):
        assert ask(guarded, "/mcp", authorization)[0]["status"] == 401
    without = served(tmp_path / "state.json", lia=None)
    assert ask(without, "/mcp", "Bearer ")[0]["status"] == 401


def test_home_assistant_reads_the_problems_with_its_own_token(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    State(problems={"m1#2": "la séance « Côtes » n'a ni jour ni semaine claire"}).save(path)
    guarded = served(path)
    sent = ask(guarded, "/v1/problems", f"Bearer {HA_TOKEN}", "GET")
    assert sent[0]["status"] == 200
    assert json.loads(sent[1]["body"]) == {
        "problems": {"m1#2": "la séance « Côtes » n'a ni jour ni semaine claire"}
    }
    assert ask(guarded, "/v1/problems", f"Bearer {HA_TOKEN}")[0]["status"] == 405
    for authorization in (None, f"Bearer {TOKEN}"):
        assert ask(guarded, "/v1/problems", authorization, "GET")[0]["status"] == 401
    without = served(path, ha=None)
    assert ask(without, "/v1/problems", "Bearer ", "GET")[0]["status"] == 401


def test_lia_reaches_the_server_over_http_with_its_token(tmp_path: Path) -> None:
    """As in the stack: uvicorn, Streamable HTTP, Lia's bearer token, another host name."""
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

        async def listed() -> list[str]:
            headers = {"Authorization": f"Bearer {TOKEN}", "Host": f"coachbox:{port}"}
            async with (
                httpx2.AsyncClient(headers=headers) as http,
                Client(
                    streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http)
                ) as client,
            ):
                return [tool.name for tool in (await client.list_tools()).tools]

        assert sorted(anyio.run(listed)) == ["check_mail", "coach_sessions"]
    finally:
        server.should_exit = True
        thread.join()
