"""coachbox's MCP server, for Lia (the home's assistant) and claude.ai (through the home's MCP
gate), with the same tools and rights for both (owner's decision of 21/12, #5): the sessions,
written directly, and a pass now.

- ``coach_sessions`` reads the sessions (the state), whether Tempo has them and whether they
  were done (the run of Garmin linked, ``coachbox.runs``);
- ``save_session`` saves a structured session (new, or replacing one by its id) and
  ``delete_session`` deletes one: Tempo is brought up to date at once, without preview;
- ``check_mail`` runs a pass at once (the same as the regular passes, never two at a time).
A call that changed something (a session saved or deleted, what Tempo has) says so in its
result's ``_meta`` (``lia/changed``). The tools' input schemas fit strict tool use of the
Claude API (``additionalProperties: false``): the e-mail pass gives the same tools to Claude
(#6), from its own server, in process, without ``check_mail`` and limited to the coach's
sessions from the week of the e-mail on (``mail_week``).
Served at ``/mcp`` with each client's own bearer token (Docker secrets ``coachbox_<client>_token``,
``COACHBOX_MCP_CLIENTS``). ``lia/changed`` is Lia's convention; other clients ignore it.

The same HTTP app serves ``GET /health`` without a token, for the monitoring: whether the last
pass went through (mailbox, Claude, Tempo), and how Garmin went, which never changes the HTTP
status (best effort).
"""

import hmac
import json
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
from mcp import types
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from starlette.types import ASGIApp, Receive, Scope, Send

from coachbox import service, texts
from coachbox.garmin import Status
from coachbox.runs import Run
from coachbox.service import ChangeError, Outcome, State
from coachbox.session import Session
from coachbox.tempo import Tempo

INSTRUCTIONS = (
    "coachbox garde les séances de course à pied (celles des e-mails du coach et celles dites "
    "en conversation) et les envoie au planning (Tempo) : une séance du coach se crée par "
    "save_session, jamais dans Tempo directement. save_session crée une séance ou la remplace "
    "(son id), delete_session la supprime : c'est fait tout de suite, sans aperçu. "
    "coach_sessions donne les séances et leur id ; check_mail relit la boîte tout de suite, "
    "quand la personne le demande."
)

Write = Callable[[Callable[[Tempo, date], Outcome]], Outcome]
"""Runs a change with Tempo and today's date, one at a time with the passes."""
Pass = Callable[[], tuple[State, State]]
"""Runs a pass now, once the pass or change running ends: the state before and after it, read
while no other can run."""


def sessions(state: State) -> list[dict[str, Any]]:
    """The sessions, by day (or week), with where each comes from, whether Tempo has it and
    whether it was done: ``done`` true (``run``: the run of Garmin linked), false (its day
    passed without a run), null (not known, or not yet). The run's distance is in
    ``COACHBOX_DISTANCE_UNIT``, under its name (``km`` or ``mi``); the sessions' own paces and
    distances are those of their schema, whatever the unit."""
    listed = [
        session.model_dump(mode="json")
        | {
            "id": ref,
            "origin": "conversation" if ref in state.said else "coach",
            "in_planning": ref in state.sent and state.sent[ref].known,
            "done": None if ref not in state.runs else state.runs[ref] is not None,
            "run": None if (run := state.runs.get(ref)) is None else _run(run),
        }
        for ref, session in state.sessions.items()
    ]
    return sorted(listed, key=lambda s: str(s["day"] or s["week"]))


def _run(run: Run) -> dict[str, Any]:
    shown = run.model_dump(mode="json", exclude={"km"})
    return shown | {texts.UNIT: None if run.km is None else texts.from_km(run.km)}


def _result(content: dict[str, Any], changed: bool) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(content, ensure_ascii=False))],
        structuredContent=content,
        meta={"lia/changed": changed},
    )


async def _change(write: Write, work: Callable[[Tempo, date], Outcome]) -> types.CallToolResult:
    """Run a change; refused, its reason reaches the client (``ToolError``)."""
    try:
        outcome = await anyio.to_thread.run_sync(write, work)
    except ChangeError as exc:
        raise ToolError(str(exc)) from exc
    return _result(outcome.model_dump(mode="json"), outcome.changed)


def build(
    state_file: Path,
    write: Write,
    run_pass: Pass | None = None,
    mail_week: date | None = None,
    mail_id: str | None = None,
) -> MCPServer:
    """The server over the state in ``state_file``; ``write`` runs one change (under the lock
    the regular passes share) and ``run_pass`` one pass under that lock, the tool
    ``check_mail`` (None: no such tool, the e-mail pass's own server). ``mail_week``: the
    e-mail pass's server for an e-mail of the week of this Monday, which changes only the
    coach's sessions from that week on (``service._check``); None: a conversation's, with
    every right. ``mail_id``: that e-mail's id, which gives its new sessions theirs
    (``service.mail_ref``)."""
    numbers: Counter[str] = Counter()

    def coach_sessions() -> dict[str, Any]:
        """Les séances : id, origine (origin : coach pour un e-mail du coach, conversation pour
        une séance dite ou modifiée en conversation), jour ou semaine, heure, durée, étapes,
        contenu, si elles sont dans le planning, et si elles sont faites d'après Garmin (done :
        true avec la course, run : début, durée en minutes, distance en km, ou en miles sous
        la clé mi ; false si son jour est passé sans course ; null si on ne le sait pas, ou pas
        encore)."""
        return {"sessions": sessions(State.load(state_file))}

    async def save_session(session: Session, id: str | None = None) -> types.CallToolResult:
        """Enregistrer une séance de course et l'envoyer au planning, tout de suite, sans
        aperçu. Sans id : une nouvelle séance ; avec l'id d'une séance (coach_sessions) : elle
        est remplacée en entier (en conversation, elle passe à l'origine conversation : les
        e-mails du coach ne la changent plus). Durée : celle donnée, sinon calculée à partir
        des étapes. Une séance dont le jour est passé ne se remplace plus (historique du
        planning). Avec son jour, son heure et une durée, elle est fixe à cette heure ; sinon
        le planning la place ce jour-là, ou dans sa semaine de préférence ce jour-là, selon le
        réglage de coachbox (sans durée, il la garde « à confirmer »). Renvoie l'id, la
        réponse du planning (tempo), ce qu'il a reçu (sent) et le problème éventuel."""

        def work(tempo: Tempo, today: date) -> Outcome:
            new_id = None
            if id is None and mail_id is not None:
                first = service.mail_ref(mail_id, session, 1)
                numbers[first] += 1
                new_id = service.mail_ref(mail_id, session, numbers[first])
            return service.save(state_file, tempo, today, session, id, mail_week, new_id)

        return await _change(write, work)

    async def delete_session(id: str) -> types.CallToolResult:
        """Supprimer une séance (son id, coach_sessions) : elle est retirée du planning tout de
        suite. Une séance dont le jour est passé reste dans l'historique du planning."""

        def work(tempo: Tempo, today: date) -> Outcome:
            return service.delete(state_file, tempo, today, id, mail_week)

        return await _change(write, work)

    tools = [Tool.from_function(fn) for fn in (coach_sessions, save_session, delete_session)]
    if run_pass is not None:

        async def check_mail() -> types.CallToolResult:
            """Relire la boîte e-mail du coach maintenant (sinon à la prochaine passe régulière) :
            les nouvelles séances partent dans le planning."""
            before, after = await anyio.to_thread.run_sync(run_pass)
            result = {
                "new_emails": len(after.read) - len(before.read),
                "sessions": sessions(after),
            }
            return _result(result, after.sent != before.sent)

        tools.append(Tool.from_function(check_mail))
    for tool in tools:  # strict tool use: every object closed, the arguments' too
        tool.parameters["additionalProperties"] = False
    return MCPServer("coachbox", instructions=INSTRUCTIONS, tools=tools)


@dataclass
class Health:
    """The outcome of the last pass, for ``GET /health``."""

    failure: str | None = None
    """What kept the last pass from going through (``coachbox.texts``); None: it went
    through."""
    finished: datetime = field(default_factory=lambda: datetime.now(UTC))
    """When the last pass ended (the start of the process before the first one)."""
    garmin: Status | None = None
    """Garmin's side of the passes; None: no Home Assistant or no Garmin integration in it,
    nothing is sent."""

    def problem(self, every: timedelta) -> str | None:
        if datetime.now(UTC) - self.finished > 2 * every:
            return texts.NO_PASS(duration=texts.more_than((2 * every).total_seconds()))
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
            body = {
                "status": "ok" if problem is None else "error",
                "problem": problem,
                "garmin": None if health.garmin is None else asdict(health.garmin),
            }
            encoded = json.dumps(body, default=datetime.isoformat).encode()
            await respond(send, 200 if problem is None else 503, encoded)
            return
        given = dict(scope["headers"]).get(b"authorization", b"")
        if not any(hmac.compare_digest(given, f"Bearer {t}".encode()) for t in tokens.values()):
            await respond(send, 401)
        else:
            await inner(scope, receive, send)

    return routed
