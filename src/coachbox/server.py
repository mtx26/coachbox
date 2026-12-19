"""coachbox's MCP server, for Lia (the home's assistant) and claude.ai (through the home's MCP
gate): the coach's sessions, and a pass now.

Two tools: ``coach_sessions`` reads the sessions the coach's e-mails describe (the state), and
``check_mail`` runs a pass at once (the same pass as every 30 minutes, never two at a time).
A pass that changed what Tempo has says so in its result's ``_meta`` (``lia/changed``).
Served at ``/mcp`` with each client's own bearer token (Docker secrets ``coachbox_lia_token``,
``coachbox_claude_token``).

The same HTTP app serves ``GET /health`` without a token, for the monitoring: whether the last
pass went through (mailbox, Gemini, Tempo).
"""

import hmac
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
from mcp import types
from mcp.server.mcpserver import MCPServer
from starlette.types import ASGIApp, Receive, Scope, Send

from coachbox.service import State

INSTRUCTIONS = (
    "coachbox lit les e-mails du coach de course à pied et envoie ses séances au planning "
    "(Tempo). coach_sessions donne les séances que le coach a envoyées ; check_mail relit la "
    "boîte tout de suite, quand la personne le demande."
)


def sessions(state: State) -> list[dict[str, Any]]:
    """The coach's sessions, by day (or week), with whether Tempo has them."""
    listed = [
        session.model_dump(mode="json", exclude={"replaces"})
        | {"id": ref, "in_planning": ref in state.sent and state.sent[ref].known}
        for ref, session in state.sessions.items()
    ]
    return sorted(listed, key=lambda s: str(s["day"] or s["week"]))


def build(state_file: Path, run_pass: Callable[[], None]) -> MCPServer:
    """The server over the state in ``state_file``; ``run_pass`` runs one pass (under the lock
    the 30-minute loop shares)."""
    server = MCPServer("coachbox", instructions=INSTRUCTIONS)

    @server.tool()
    def coach_sessions() -> dict[str, Any]:
        """Les séances que le coach a envoyées (jour ou semaine, heure, durée, contenu) et si
        elles sont dans le planning."""
        return {"sessions": sessions(State.load(state_file))}

    @server.tool()
    async def check_mail() -> types.CallToolResult:
        """Relire la boîte e-mail du coach maintenant (sinon toutes les 30 minutes) : les
        nouvelles séances partent dans le planning."""
        before = State.load(state_file)
        await anyio.to_thread.run_sync(run_pass)
        after = State.load(state_file)
        result = {
            "new_emails": len(after.read) - len(before.read),
            "sessions": sessions(after),
        }
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=json.dumps(result, ensure_ascii=False))],
            structuredContent=result,
            meta={"lia/changed": after.sent != before.sent},
        )

    return server


@dataclass
class Health:
    """The outcome of the last pass, for ``GET /health``."""

    failure: str | None = None
    """What kept the last pass from going through, in French; None: it went through."""
    finished: datetime = field(default_factory=lambda: datetime.now(UTC))
    """When the last pass ended (the start of the process before the first one)."""

    def problem(self, every: timedelta) -> str | None:
        if datetime.now(UTC) - self.finished > 2 * every:
            return "Aucune passe terminée depuis plus d'une heure."
        return self.failure


def app(server: MCPServer, tokens: Mapping[str, str], health: Health, every: timedelta) -> ASGIApp:
    """The HTTP app: ``GET /health`` for anyone (200, or 503 with the problem), ``/mcp`` only
    for the bearer token of a client in ``tokens`` (client -> token; empty: nothing)."""
    inner = server.streamable_http_app(host="0.0.0.0")  # noqa: S104 - in the stack's network

    async def respond(send: Send, status: int, body: bytes = b"") -> None:
        headers = [(b"content-type", b"application/json")] if body else []
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def routed(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await inner(scope, receive, send)
            return
        if scope["path"] == "/health":
            problem = health.problem(every)
            body = {"status": "ok" if problem is None else "error", "problem": problem}
            await respond(send, 200 if problem is None else 503, json.dumps(body).encode())
            return
        given = dict(scope["headers"]).get(b"authorization", b"")
        if not any(hmac.compare_digest(given, f"Bearer {t}".encode()) for t in tokens.values()):
            await respond(send, 401)
        else:
            await inner(scope, receive, send)

    return routed
