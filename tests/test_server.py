"""The MCP server for Lia and claude.ai, in process (no network): the sessions, saved and deleted
with the same tools for both, a pass on request, each client with its own token; schemas fit for
strict tool use."""

import json
import logging
import socket
import threading
import time
from collections.abc import Callable, Mapping, MutableMapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
import uvicorn
from fake_ha import FakeHomeAssistant
from fake_tempo import FakeTempo
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from coachbox import coach, texts
from coachbox.__main__ import Settings
from coachbox.coach import Report
from coachbox.garmin import Status, Sync
from coachbox.server import Health, app, build
from coachbox.service import Outcome, Sent, State
from coachbox.session import Session
from coachbox.tempo import Tempo

TOKEN = "T" * 32
CLAUDE = "C" * 32
TOKENS = {"lia": TOKEN, "claude": CLAUDE}


TODAY = date(2026, 11, 20)


def session(title: str, day: date | None, week: date | None = None) -> Session:
    return Session(
        kind="training",
        title=title,
        day=day,
        week=week,
        start_time=None,
        duration_minutes=60,
        blocks=[],
        notes="",
    )


class Planning:
    """Tempo's API, simulated: the calls received."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        name = request.url.path.removeprefix("/v1/operations/")
        self.calls.append((name, json.loads(request.content)))
        result = {"deleted": "a1"} if name == "delete_event" else {"outcome": "created"}
        return httpx2.Response(200, json={"ok": True, "result": result})

    def write(self, work: Callable[[Tempo, date], Outcome]) -> Outcome:
        with httpx2.Client(base_url="http://tempo", transport=httpx2.MockTransport(self)) as http:
            return work(Tempo(http, "flexible"), TODAY)


def unused(work: Callable[[Tempo, date], Outcome]) -> Outcome:
    raise AssertionError("no change expected")


def no_pass() -> tuple[State, State]:
    raise AssertionError("no pass expected")


def saved(path: Path) -> State:
    state = State(
        read=["<m1>"],
        sessions={
            "<m1>#2": session("Fractionné", date(2026, 11, 26)),
            "<m1>#1": session("Footing", date(2026, 11, 24)),
        },
        sent={"<m1>#1": Sent(element={"title": "Footing"}, known=True)},
        said={"<m1>#2"},  # changed in conversation
    )
    state.save(path)
    return state


async def call(path: Path, run_pass: Any, tool: str) -> Any:
    async with Client(build(path, unused, run_pass)) as client:
        return await client.call_tool(tool, {})


def test_the_coach_s_sessions_by_day_with_whether_the_planning_has_them(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    saved(path)
    result = anyio.run(call, path, no_pass, "coach_sessions")
    listed = result.structured_content["sessions"]
    assert [(s["id"], s["title"], s["day"], s["origin"], s["in_planning"]) for s in listed] == [
        ("<m1>#1", "Footing", "2026-11-24", "coach", True),
        ("<m1>#2", "Fractionné", "2026-11-26", "conversation", False),
    ]
    assert "replaces" not in listed[0]


def test_check_mail_runs_a_pass_and_says_when_the_planning_changed(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    state = saved(path)
    passes: list[int] = []

    def run_pass() -> tuple[State, State]:  # a new e-mail read, its session sent to Tempo
        passes.append(1)
        before = State.load(path)
        state.read.append("<m2>")
        state.sessions["<m2>#1"] = session("Sortie longue", None, week=date(2026, 11, 23))
        state.sent["<m2>#1"] = Sent(element={"title": "Sortie longue"}, known=True)
        state.save(path)
        return before, State.load(path)

    result = anyio.run(call, path, run_pass, "check_mail")
    assert passes == [1]
    assert result.structured_content["new_emails"] == 1
    assert len(result.structured_content["sessions"]) == 3
    assert result.meta["lia/changed"] is True

    again = anyio.run(call, path, lambda: (State.load(path), State.load(path)), "check_mail")
    assert again.structured_content["new_emails"] == 0
    assert again.meta["lia/changed"] is False


def test_check_mail_never_takes_as_its_own_the_regular_pass_it_waited_for(tmp_path: Path) -> None:
    """One pass at a time (the lock of ``__main__``): check_mail asked during a regular pass
    waits for it; what that pass read and sent is not check_mail's."""
    path = tmp_path / "state.json"
    state = saved(path)
    lock = threading.Lock()
    running, waiting = threading.Event(), threading.Event()

    def regular() -> None:  # reads a new e-mail and sends its session, once check_mail waits
        with lock:
            running.set()
            waiting.wait(5)
            state.read.append("<m2>")
            state.sent["<m2>#1"] = Sent(element={"title": "Sortie longue"}, known=True)
            state.save(path)

    def run_pass() -> tuple[State, State]:  # as __main__: nothing new by then
        waiting.set()
        with lock:
            before = State.load(path)
            return before, State.load(path)

    passing = threading.Thread(target=regular)
    passing.start()
    running.wait(5)
    result = anyio.run(call, path, run_pass, "check_mail")
    passing.join()
    assert result.structured_content["new_emails"] == 0
    assert result.meta["lia/changed"] is False


def served(path: Path, tokens: Mapping[str, str] = TOKENS, health: Health | None = None) -> Any:
    return app(build(path, unused, no_pass), tokens, health or Health(), timedelta(minutes=30))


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


@pytest.fixture
def required(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """The required settings, set (invented)."""
    for name in ("imap_host", "imap_user", "imap_password", "sender", "authserv_id"):
        monkeypatch.setenv(f"COACHBOX_{name.upper()}", "x")
    monkeypatch.setenv("COACHBOX_TEMPO_URL", "http://api:8000")
    monkeypatch.setenv("COACHBOX_TEMPO_TOKEN", "t" * 32)
    monkeypatch.setenv("COACHBOX_ANTHROPIC_API_KEY", "sk-ant-test")
    return monkeypatch


def test_settings_refuse_one_token_for_two_clients(required: pytest.MonkeyPatch) -> None:
    monkeypatch = required
    # Left in the stack until the e-mails are checked with Claude (#6): ignored.
    monkeypatch.setenv("COACHBOX_VERTEX_PROJECT_ID", "project")
    assert Settings().tokens == {}  # each optional
    assert Settings().claude_model == "claude-sonnet-5-5"
    monkeypatch.setenv("COACHBOX_LIA_TOKEN", TOKEN)
    assert Settings().tokens == {"lia": TOKEN}
    monkeypatch.setenv("COACHBOX_CLAUDE_TOKEN", CLAUDE)
    assert Settings().tokens == TOKENS
    monkeypatch.setenv("COACHBOX_CLAUDE_TOKEN", f"{TOKEN}\n")
    with pytest.raises(ValidationError, match="its own token"):
        Settings()


def test_the_mcp_clients_are_named_by_a_setting(
    required: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    required.setattr("coachbox.__main__.SECRETS_DIR", tmp_path)
    (tmp_path / "coachbox_phone_token").write_text(f"{TOKEN}\n")  # a Docker secret
    required.setenv("COACHBOX_LIA_TOKEN", CLAUDE)  # no longer a client: not served
    required.setenv("COACHBOX_MCP_CLIENTS", "phone, laptop")
    settings = Settings()
    assert settings.mcp_clients == ["phone", "laptop"]
    assert settings.tokens == {"phone": TOKEN}  # laptop has no token: not served
    required.setenv("COACHBOX_MCP_CLIENTS", "Phone")  # its secret's name, in lower case
    with pytest.raises(ValidationError, match="mcp_clients"):
        Settings()


def test_the_household_s_settings_default_to_its_values(required: pytest.MonkeyPatch) -> None:
    required.setenv("COACHBOX_SENDER", "coach@club.be")  # its former name
    settings = Settings()
    assert settings.senders == ["coach@club.be"]
    assert (settings.imap_port, settings.imap_timeout, settings.imap_max_bytes) == (
        993,
        60.0,
        1_000_000,
    )
    assert (settings.poll_interval, settings.lookback_days) == (30.0, 14)
    assert (settings.tempo_timeout, settings.port, settings.mcp_clients) == (
        60.0,
        8000,
        ["lia", "claude"],
    )
    assert (settings.claude_effort, settings.claude_max_tokens) == ("medium", 16_000)
    assert (settings.claude_turns, settings.claude_timeout) == (20, 300.0)
    assert settings.instruction() == coach.INSTRUCTION
    assert (settings.language, settings.distance_unit) == ("fr", "km")
    required.setenv("COACHBOX_SENDERS", "coach@club.be, adjoint@club.be")
    required.setenv("COACHBOX_LANGUAGE", "en")
    required.setenv("COACHBOX_DISTANCE_UNIT", "mi")
    settings = Settings()
    assert settings.senders == ["coach@club.be", "adjoint@club.be"]
    assert (settings.language, settings.distance_unit) == ("en", "mi")


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("IMAP_PORT", "0"),
        ("IMAP_PORT", "65536"),
        ("PORT", "0"),
        ("PORT", "65536"),
        ("IMAP_TIMEOUT", "0"),
        ("IMAP_MAX_BYTES", "0"),
        ("POLL_INTERVAL", "0"),
        ("LOOKBACK_DAYS", "0"),
        ("TEMPO_TIMEOUT", "0"),
        ("GARMIN_RUNS_DAYS", "0"),
        ("CLAUDE_EFFORT", "extreme"),
        ("CLAUDE_MAX_TOKENS", "0"),
        ("CLAUDE_TURNS", "0"),
        ("CLAUDE_TIMEOUT", "0"),
        ("SENDERS", " , "),
        ("LANGUAGE", "de"),
        ("DISTANCE_UNIT", "miles"),
    ],
)
def test_settings_out_of_bounds_stop_coachbox(
    required: pytest.MonkeyPatch, name: str, value: str
) -> None:
    required.setenv(f"COACHBOX_{name}", value)
    with pytest.raises(ValidationError, match=name.lower()):
        Settings()


def test_the_highest_ports_are_accepted(required: pytest.MonkeyPatch) -> None:
    required.setenv("COACHBOX_IMAP_PORT", "65535")
    required.setenv("COACHBOX_PORT", "1")
    assert (Settings().imap_port, Settings().port) == (65535, 1)


def test_the_coach_s_part_of_the_instruction_comes_from_a_file(
    required: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    guide = tmp_path / "coach.md"
    guide.write_text("The coach writes in English.\n", encoding="utf-8")
    required.setenv("COACHBOX_COACH_PROMPT_FILE", str(guide))
    instruction = Settings().instruction()
    assert instruction.startswith(coach.RULES)  # the rules stay
    assert instruction.endswith("The coach writes in English.\n")
    assert "Repos" not in instruction  # the default coach's words are gone
    guide.unlink()
    with pytest.raises(FileNotFoundError):  # at startup, not at the first e-mail
        Settings().instruction()


def test_home_assistant_s_settings_have_defaults(required: pytest.MonkeyPatch) -> None:
    settings = Settings()
    assert (settings.ha_url, settings.ha_notify_token) == (None, None)  # optional
    assert (settings.ha_notify_phones, settings.ha_timeout) == ([], 30.0)  # none: not notified
    assert settings.ha_notify_title == "coachbox"
    assert (settings.garmin, settings.garmin_timeout) == (True, 180.0)
    assert settings.garmin_runs_days == 7
    required.setenv(
        "COACHBOX_HA_NOTIFY_PHONES", "notify.mobile_app_phone_a, notify.mobile_app_phone_b"
    )
    required.setenv("COACHBOX_HA_NOTIFY_TITLE", "Entraînement")
    required.setenv("COACHBOX_HA_TIMEOUT", "10")
    required.setenv("COACHBOX_GARMIN", "false")  # never sent, even with the integration
    required.setenv("COACHBOX_GARMIN_TIMEOUT", "300")
    required.setenv("COACHBOX_GARMIN_RUNS_DAYS", "14")
    settings = Settings()
    assert settings.ha_notify_phones == ["notify.mobile_app_phone_a", "notify.mobile_app_phone_b"]
    assert settings.ha_timeout == 10.0
    assert settings.ha_notify_title == "Entraînement"
    assert (settings.garmin, settings.garmin_timeout) == (False, 300.0)
    assert settings.garmin_runs_days == 14
    for other in ("notify.notify", "script.notifier", "mobile_app_phone_a"):  # phones only
        required.setenv("COACHBOX_HA_NOTIFY_PHONES", f"notify.mobile_app_phone_a,{other}")
        with pytest.raises(ValidationError, match="ha_notify_phones"):
            Settings()


def test_the_coach_s_days_are_preferences_unless_set_fixed(required: pytest.MonkeyPatch) -> None:
    assert Settings().coach_days == "flexible"
    required.setenv("COACHBOX_COACH_DAYS", "fixed")
    assert Settings().coach_days == "fixed"
    required.setenv("COACHBOX_COACH_DAYS", "strict")
    with pytest.raises(ValidationError, match="coach_days"):
        Settings()


def test_health_without_a_token_says_what_kept_the_last_pass_from_going_through(
    tmp_path: Path,
) -> None:
    health = Health()
    guarded = served(tmp_path / "state.json", health=health)
    sent = ask(guarded, "/health", None, "GET")
    assert sent[0]["status"] == 200
    assert json.loads(sent[1]["body"]) == {"status": "ok", "problem": None, "garmin": None}
    health.failure = "Le planning est injoignable (Tempo: HTTP 503)."
    sent = ask(guarded, "/health", None, "GET")
    assert sent[0]["status"] == 503
    assert json.loads(sent[1]["body"])["problem"] == health.failure
    health.failure = None
    health.finished = datetime.now(UTC) - timedelta(hours=2)  # the passes stopped
    sent = ask(guarded, "/health", None, "GET")
    assert sent[0]["status"] == 503
    assert json.loads(sent[1]["body"])["problem"] == (
        "Aucune passe terminée depuis plus d'une heure."  # twice the 30 minutes between passes
    )


def test_health_waits_twice_the_interval_between_passes() -> None:
    health = Health(finished=datetime.now(UTC) - timedelta(minutes=19))
    assert health.problem(timedelta(minutes=10)) is None
    health.finished = datetime.now(UTC) - timedelta(minutes=21)
    assert (
        health.problem(timedelta(minutes=10)) == "Aucune passe terminée depuis plus de 20 minutes."
    )


def test_health_says_how_garmin_went_without_changing_its_status(tmp_path: Path) -> None:
    health = Health(garmin=Status())
    guarded = served(tmp_path / "state.json", health=health)
    assert json.loads(ask(guarded, "/health", None, "GET")[1]["body"])["garmin"] == {
        "synced": None,
        "error": None,
        "error_at": None,
    }
    assert health.garmin is not None
    health.garmin.failed(texts.GARMIN_SETUP(), datetime(2026, 11, 20, 8, tzinfo=UTC))
    health.garmin.synced = datetime(2026, 11, 20, 7, 30, tzinfo=UTC)
    sent = ask(guarded, "/health", None, "GET")
    assert sent[0]["status"] == 200
    assert json.loads(sent[1]["body"]) == {
        "status": "ok",
        "problem": None,
        "garmin": {
            "synced": "2026-11-20T07:30:00+00:00",
            "error": texts.GARMIN_SETUP(),
            "error_at": "2026-11-20T08:00:00+00:00",
        },
    }


def test_health_never_tells_a_session_to_anyone(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """/health has no token: a Garmin failure is told there without the session (its title,
    day or id) nor what Home Assistant or Garmin answered, which only the log gives."""
    ha = FakeHomeAssistant()
    to_garmin = Sync(ha.client(), timeout=180.0, tz=UTC)
    tempo = Tempo(FakeTempo().client(), "flexible")  # as before Tempo#42: the sessions' days
    state = State(sessions={"0123456789ab": session("Séance secrète", date(2026, 11, 26))})
    health = Health()
    guarded = served(tmp_path / "state.json", health=health)
    for failing in ({"create_workout"}, {"delete_workout"}):  # sending, then removing
        ha.failing = failing
        with caplog.at_level(logging.WARNING):
            to_garmin(state, TODAY, lambda: None, tempo)
        health.garmin = to_garmin.status
        sent = ask(guarded, "/health", None, "GET")
        said = json.loads(sent[1]["body"])
        body = json.dumps(said, ensure_ascii=False)  # as read, not \u-escaped
        error = said["garmin"]["error"]
        assert sent[0]["status"] == 200 and error.startswith(("Envoi", "Retrait"))
        assert "Séance secrète" not in body and "0123456789ab" not in body
        assert "26/11" not in error and "2026-11-26" not in error and "101" not in error
        assert "failed" not in body  # Home Assistant's message: "Failed to ...: POST failed"
        assert "0123456789ab" in caplog.text and "POST failed: 503" in caplog.text  # the log
        ha.failing = set()
        to_garmin(state, TODAY, lambda: None, tempo)  # sent, then removed
        state.sessions.clear()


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

        for token in (TOKEN, CLAUDE):  # the same tools for both
            assert sorted(anyio.run(listed, token)) == [
                "check_mail",
                "coach_sessions",
                "delete_session",
                "save_session",
            ]
    finally:
        server.should_exit = True
        thread.join()


FOOTING = {
    "kind": "training",
    "title": "Footing",
    "day": "2026-11-24",
    "week": None,
    "start_time": "07:00",
    "duration_minutes": None,
    "blocks": [
        {
            "repeat": 1,
            "steps": [
                {
                    "type": "interval",
                    "seconds": 2700,
                    "meters": None,
                    "pace": None,
                    "heart_rate": {"low": 130, "high": 145},
                    "description": "",
                }
            ],
        }
    ],
    "notes": "",
}


def test_a_session_is_saved_changed_and_deleted_directly(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    planning = Planning()

    async def use() -> list[Any]:
        async with Client(build(path, planning.write, no_pass)) as client:
            created = await client.call_tool("save_session", {"session": FOOTING})
            ref = created.structured_content["id"]
            changed = await client.call_tool(
                "save_session", {"session": FOOTING | {"start_time": None}, "id": ref}
            )
            listed = await client.call_tool("coach_sessions", {})
            deleted = await client.call_tool("delete_session", {"id": ref})
            unknown = await client.call_tool("delete_session", {"id": ref})
            return [created, changed, listed, deleted, unknown]

    created, changed, listed, deleted, unknown = anyio.run(use)
    ref = created.structured_content["id"]
    assert created.structured_content == {
        "id": ref,
        "tempo": "created",
        "sent": planning.calls[0][1],
        "problem": None,
    }
    assert planning.calls[0][1] == {
        "source": "coach",
        "external_id": ref,
        "kind": "training",
        "title": "Footing",
        "notes": "Effort 45 min à 130-145 bpm",
        "scheduling": "fixed",
        "start": "2026-11-24T07:00",
        "duration_minutes": 45,  # from its steps
    }
    assert created.meta["lia/changed"] is True
    assert changed.structured_content["sent"]["scheduling"] == "flexible"  # same id, updated
    assert [s["id"] for s in listed.structured_content["sessions"]] == [ref]
    assert listed.structured_content["sessions"][0]["blocks"] == FOOTING["blocks"]
    assert deleted.structured_content["tempo"] == "deleted"
    assert [name for name, _ in planning.calls] == ["create_event", "create_event", "delete_event"]
    assert unknown.is_error and "inconnue" in unknown.content[0].text


def test_a_session_outside_the_schema_is_refused(tmp_path: Path) -> None:
    async def use() -> Any:
        async with Client(build(tmp_path / "state.json", unused, no_pass)) as client:
            wrong = FOOTING | {"day": None}  # nor week
            return await client.call_tool("save_session", {"session": wrong})

    assert anyio.run(use).is_error


ALLOWED_FORMATS = {"date-time", "time", "date", "duration", "email", "hostname", "uri"}
ALLOWED_FORMATS |= {"ipv4", "ipv6", "uuid"}
UNSUPPORTED = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}
UNSUPPORTED |= {"minLength", "maxLength", "maxItems", "uniqueItems", "oneOf", "not"}


def strict_rules(schema: dict[str, Any]) -> tuple[list[str], int, int]:
    """What a strict tool schema of the Claude API refuses, then its optional parameters and its
    parameters with a union (platform.claude.com, structured outputs, schema rules)."""
    broken: list[str] = []
    optional = unions = 0
    refs: dict[str, set[str]] = {}

    def walk(node: Any, where: str, owner: str) -> None:
        nonlocal optional, unions
        if isinstance(node, list):
            for item in node:
                walk(item, where, owner)
            return
        if not isinstance(node, dict):
            return
        if node.get("type") == "object" or "properties" in node:
            if node.get("additionalProperties") is not False:
                broken.append(f"{where}: additionalProperties")
            properties = node.get("properties", {})
            optional += len(set(properties) - set(node.get("required", [])))
            unions += sum(
                "anyOf" in p or isinstance(p.get("type"), list) for p in properties.values()
            )
        broken.extend(f"{where}: {key}" for key in UNSUPPORTED & set(node))
        if "format" in node and node["format"] not in ALLOWED_FORMATS:
            broken.append(f"{where}: format {node['format']}")
        if node.get("minItems", 0) > 1:
            broken.append(f"{where}: minItems")
        if "anyOf" in node and {"type", "properties"} & set(node):
            broken.append(f"{where}: anyOf beside type")
        if "$ref" in node:
            refs.setdefault(owner, set()).add(node["$ref"].removeprefix("#/$defs/"))
        for key, value in node.items():
            if key == "$defs":
                for name, definition in value.items():
                    walk(definition, f"{where}/{name}", name)
            elif key != "$ref":
                walk(value, f"{where}/{key}", owner)

    walk(schema, "", "")

    def recursive(name: str, seen: frozenset[str]) -> bool:
        return name in seen or any(recursive(r, seen | {name}) for r in refs.get(name, ()))

    broken += [f"recursive: {name}" for name in refs if name and recursive(name, frozenset())]
    return broken, optional, unions


def test_the_tools_fit_strict_tool_use_of_the_claude_api(tmp_path: Path) -> None:
    """The e-mail pass gives Claude the same tools with ``strict: true``, all but check_mail (no
    pass in a pass), and its final report as a structured output: together within the limits of
    one request (24 optional, 16 unions)."""

    async def schemas(run_pass: Any) -> dict[str, dict[str, Any]]:
        async with Client(build(tmp_path / "state.json", unused, run_pass)) as client:
            return {t.name: t.input_schema for t in (await client.list_tools()).tools}

    found = anyio.run(schemas, no_pass)
    assert sorted(found) == ["check_mail", "coach_sessions", "delete_session", "save_session"]
    assert sorted(anyio.run(schemas, None)) == ["coach_sessions", "delete_session", "save_session"]
    checked = [strict_rules(schema) for schema in [*found.values(), Report.model_json_schema()]]
    assert [problem for broken, _, _ in checked for problem in broken] == []
    assert sum(optional for _, optional, _ in checked) <= 24
    assert sum(unions for _, _, unions in checked) <= 16
