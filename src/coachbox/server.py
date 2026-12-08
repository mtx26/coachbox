"""coachbox's MCP server, for Lia (the home's assistant): the coach's sessions, and a pass now.

Two tools: ``coach_sessions`` reads the sessions the coach's e-mails describe (the state), and
``check_mail`` runs a pass at once (the same pass as every 30 minutes, never two at a time).
A pass that changed what Tempo has says so in its result's ``_meta`` (``lia/changed``).
Served at ``/mcp`` with a bearer token (Docker secret ``coachbox_lia_token``).

The same HTTP app serves ``GET /v1/problems`` to coachbox's Home Assistant integration, with its
own bearer token (Docker secret ``coachbox_ha_token``): what the coach sent that did not reach
the planning, and why (``State.problems``), which Home Assistant notifies.
"""

import hmac
import json
from collections.abc import Callable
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


PROBLEMS_PATH = "/v1/problems"


def app(
    server: MCPServer, state_file: Path, lia_token: str | None, ha_token: str | None
) -> ASGIApp:
    """The HTTP app: ``/mcp`` only for Lia's bearer token, ``GET /v1/problems`` only for Home
    Assistant's (a token not set opens nothing)."""
    inner = server.streamable_http_app(host="0.0.0.0")  # noqa: S104 - in the stack's network

    async def respond(send: Send, status: int, body: bytes = b"") -> None:
        headers = [(b"content-type", b"application/json")] if body else []
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def routed(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await inner(scope, receive, send)
            return
        problems = scope["path"] == PROBLEMS_PATH
        token = ha_token if problems else lia_token
        given = dict(scope["headers"]).get(b"authorization", b"")
        if token is None or not hmac.compare_digest(given, f"Bearer {token}".encode()):
            await respond(send, 401)
        elif not problems:
            await inner(scope, receive, send)
        elif scope["method"] != "GET":
            await respond(send, 405)
        else:
            found = State.load(state_file).problems
            await respond(send, 200, json.dumps({"problems": found}).encode())

    return routed
