"""coachbox process: one pass every ``COACHBOX_POLL_INTERVAL`` until SIGTERM
(``python -m coachbox``), and the HTTP server on ``COACHBOX_PORT`` (``coachbox.server``):
``/health``, and the MCP server for each client with its own token (``COACHBOX_MCP_CLIENTS``:
Lia, claude.ai through the MCP gate), whose changes run one at a time with
the passes. In a pass, Claude reads each new e-mail with the same tools, from a server of its
own in process; Garmin is brought up to date at its end, through Home Assistant's Garmin
Connect integration, whose runs are then linked to the sessions. The problems are notified
through Home Assistant when it is configured.

Configuration: environment variables ``COACHBOX_*`` and Docker secrets mounted in
``/run/secrets`` (file ``coachbox_<field>``), docs/configuration.md.
"""

import logging
import os
import signal
import threading
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Self
from zoneinfo import ZoneInfo

import httpx2
import uvicorn
from anthropic import AsyncAnthropic
from mcp.server.mcpserver import MCPServer
from pydantic import (
    AliasChoices,
    AwareDatetime,
    Field,
    PrivateAttr,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from coachbox import coach, garmin, texts
from coachbox.claude import Claude, Effort
from coachbox.coach import CoachDays
from coachbox.mail import Mailbox
from coachbox.notify import Notifier
from coachbox.runs import DAYS, Runs
from coachbox.server import Health, app, build
from coachbox.service import LOOKBACK, Outcome, State, run_once
from coachbox.tempo import Tempo

logger = logging.getLogger("coachbox")
SECRETS_DIR = Path("/run/secrets")


Phone = Annotated[str, StringConstraints(pattern=r"^notify\.mobile_app_\w+$")]
"""A phone's Home Assistant service, created by the Companion App."""
Client = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]+$")]
"""An MCP client's name: its token is the secret ``coachbox_<name>_token``."""


def _listed(value: Any) -> Any:
    """A comma-separated environment variable as a list."""
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="COACHBOX_",
        hide_input_in_errors=True,
        secrets_dir=SECRETS_DIR if SECRETS_DIR.is_dir() else None,
    )

    imap_host: str
    imap_user: str
    imap_password: SecretStr
    """Docker secret ``coachbox_imap_password`` (an application password)."""
    imap_mailbox: str = "INBOX"
    imap_port: int = Field(993, gt=0, le=65535)
    imap_timeout: float = Field(60.0, gt=0)
    imap_max_bytes: int = Field(1_000_000, gt=0)
    """Larger e-mails are never downloaded (IMAP ``SMALLER``)."""
    senders: Annotated[list[str], NoDecode] = Field(
        min_length=1, validation_alias=AliasChoices("coachbox_senders", "coachbox_sender")
    )
    """The coach's addresses, separated by commas: the ONLY senders whose e-mails are read
    (exact addresses). ``COACHBOX_SENDER``, its former name, is still read."""
    lookback_days: int = Field(LOOKBACK.days, gt=0)
    """E-mails searched: those received during the last days."""
    poll_interval: float = Field(30.0, gt=0)
    """Minutes between two passes."""
    authserv_id: str
    """authserv-id of the user's receiving server (first word of its ``Authentication-Results``
    header, e.g. ``mx.google.com``): only its verdict is trusted."""
    tempo_url: str
    """Tempo's API, e.g. ``http://api:8000``."""
    tempo_token: SecretStr
    """Docker secret ``coachbox_tempo_token``: Tempo's API token."""
    tempo_timeout: float = Field(60.0, gt=0)
    anthropic_api_key: SecretStr
    """Docker secret ``coachbox_anthropic_api_key``: the key of the Claude API, Lia's (its secret
    ``lia_anthropic_api_key``)."""
    claude_model: str = "claude-sonnet-5-5"
    claude_effort: Effort = "medium"
    claude_max_tokens: int = Field(16_000, gt=0)
    claude_turns: int = Field(20, gt=0)
    claude_timeout: float = Field(300.0, gt=0)
    """Seconds at most for one e-mail, its tool calls included."""
    coach_prompt_file: Path | None = None
    """Optional: how the coach writes (language, abbreviations, weekly plan table), replacing
    ``coachbox.coach.COACH`` in Claude's instruction; the rules stay."""
    coach_days: CoachDays = "flexible"
    """How the coach's day of a training reaches Tempo: ``flexible``, a preference (Tempo places
    it in its week); ``fixed``, a constraint (Tempo chooses only its time that day)."""
    timezone: str = "Europe/Brussels"
    """Tempo's timezone: the day that is « today » (past sessions are not sent) and the day of
    an e-mail."""
    state_file: Path = Path("/state/state.json")
    mcp_clients: Annotated[list[Client], NoDecode] = ["lia", "claude"]
    """The MCP server's clients, separated by commas: each one is served with its own token,
    the Docker secret ``coachbox_<name>_token`` (or ``COACHBOX_<NAME>_TOKEN``); without it, not
    served. Here Lia and claude.ai, through the home's MCP gate (infrastructure#10)."""
    port: int = Field(8000, gt=0, le=65535)
    ha_url: str | None = None
    """Optional, Home Assistant's URL, e.g. ``http://homeassistant:8123``: with
    ``ha_notify_token``, each problem is notified once to ``ha_notify_phones``, and the
    sessions go to Garmin through its Garmin Connect integration, when it is loaded."""
    ha_notify_token: SecretStr | None = None
    """Docker secret ``coachbox_ha_notify_token``, optional: a long-lived access token of Home
    Assistant (a user without administrator rights is enough)."""
    ha_notify_phones: Annotated[list[Phone], NoDecode] = []
    """The phones notified of each problem: their Home Assistant services
    ``notify.mobile_app_<device>``, separated by commas. None: nothing is notified."""
    ha_notify_title: str = "coachbox"
    """The title of the notifications."""
    ha_timeout: float = Field(30.0, gt=0)
    """Seconds Home Assistant may take to answer a notification or ``GET /api/config``."""
    garmin: bool = True
    """Send the sessions to Garmin through Home Assistant's Garmin Connect integration, when it
    is loaded; false: never."""
    garmin_timeout: float = Field(180.0, gt=0)
    """Seconds a Garmin service call may take: the integration calls Garmin, then refreshes its
    activity data (up to 60 s) before it answers. A creation cut short may still happen,
    unknown to coachbox: a duplicate at the next pass."""
    garmin_runs_days: int = Field(DAYS, gt=0)
    """The sessions of the last days, today included, linked to the runs of their day that
    Home Assistant's Garmin Connect integration lists (its latest 10 activities)."""
    language: texts.Language = "fr"
    """The language of the texts coachbox emits (``coachbox.texts``): the problems, ``/health``,
    the MCP tools' refusals, the sessions' text in Tempo."""
    distance_unit: texts.Unit = "km"
    """The unit of the distances and paces in those texts and of the runs shown; the sessions
    keep meters and seconds per km."""
    since: AwareDatetime | None = None
    """Optional, ISO 8601 with its offset: an e-mail sent before (``Date`` header) is never
    read, e.g. the e-mails an earlier reader already imported (docs/configuration.md)."""

    _tokens: dict[str, str] = PrivateAttr(default_factory=dict)

    _lists = field_validator("ha_notify_phones", "senders", "mcp_clients", mode="before")(_listed)

    @model_validator(mode="after")
    def _read_tokens(self) -> Self:
        # The clients are named by a setting: their secrets cannot be fields.
        for name in self.mcp_clients:
            file = SECRETS_DIR / f"coachbox_{name}_token"
            value = os.environ.get(f"COACHBOX_{name.upper()}_TOKEN")
            if value is None and file.is_file():
                value = file.read_text()
            if token := (value or "").strip():
                self._tokens[name] = token
        if len(set(self._tokens.values())) < len(self._tokens):
            # One token per client: each can be revoked alone.
            raise ValueError("each MCP client needs its own token")
        return self

    @property
    def tokens(self) -> dict[str, str]:
        """Each served MCP client's token (stripped), by name."""
        return self._tokens

    def instruction(self) -> str:
        """Claude's instruction for the coach's e-mails."""
        if self.coach_prompt_file is None:
            return coach.INSTRUCTION
        return coach.instruction(self.coach_prompt_file.read_text(encoding="utf-8"))


def secret(value: SecretStr | None) -> str | None:
    """The secret as clients read it (stripped); empty: not set."""
    return (value.get_secret_value().strip() or None) if value else None


def main() -> None:  # pragma: no cover - process loop, the pass is tested
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings()
    texts.use(settings.language, settings.distance_unit)  # before any text is written
    tz = ZoneInfo(settings.timezone)
    mailbox = Mailbox(
        settings.imap_host,
        settings.imap_user,
        settings.imap_password.get_secret_value(),
        settings.senders,
        settings.authserv_id,
        tz,
        mailbox=settings.imap_mailbox,
        port=settings.imap_port,
        cutoff=settings.since,
        timeout=settings.imap_timeout,
        max_bytes=settings.imap_max_bytes,
    )
    instruction = settings.instruction()  # a missing file stops coachbox at startup
    interval = timedelta(minutes=settings.poll_interval)
    lookback = timedelta(days=settings.lookback_days)
    stop = threading.Event()
    # Also with the server: uvicorn calls these handlers back when it stops on a signal.
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    lock = threading.Lock()  # one pass or change at a time: the loop's, or a client's
    health = Health()
    headers = {"Authorization": f"Bearer {settings.tempo_token.get_secret_value()}"}
    with ExitStack() as stack:
        http = stack.enter_context(
            httpx2.Client(
                base_url=settings.tempo_url, headers=headers, timeout=settings.tempo_timeout
            )
        )
        notify, to_garmin, runs = None, None, None
        ha_token = secret(settings.ha_notify_token)
        if settings.ha_url and ha_token:
            ha = stack.enter_context(
                httpx2.Client(
                    base_url=settings.ha_url,
                    headers={"Authorization": f"Bearer {ha_token}"},
                    timeout=settings.ha_timeout,
                )
            )
            if settings.ha_notify_phones:
                notify = Notifier(ha, settings.ha_notify_phones, settings.ha_notify_title)
            else:
                logger.info("no phone in COACHBOX_HA_NOTIFY_PHONES: nothing is notified")
            if settings.garmin:
                to_garmin = garmin.Sync(ha, settings.garmin_timeout, tz)
                runs = Runs(ha, tz, settings.garmin_runs_days)

        def write_now(work: Callable[[Tempo, date], Outcome]) -> Outcome:
            return work(Tempo(http, settings.coach_days), datetime.now(tz).date())

        def write(work: Callable[[Tempo, date], Outcome]) -> Outcome:
            with lock:
                return write_now(work)

        key = settings.anthropic_api_key.get_secret_value().strip()
        claude = Claude(
            lambda: AsyncAnthropic(api_key=key),
            settings.claude_model,
            effort=settings.claude_effort,
            max_tokens=settings.claude_max_tokens,
            turns=settings.claude_turns,
            read_seconds=settings.claude_timeout,
        )

        def tools(week: date, mail_id: str) -> MCPServer:
            # The pass's own tools change at once: the pass already holds the lock.
            return build(settings.state_file, write_now, mail_week=week, mail_id=mail_id)

        def run_pass() -> tuple[State, State]:
            with lock:
                before = State.load(settings.state_file)
                today = datetime.now(tz).date()
                try:
                    health.failure = run_once(
                        mailbox,
                        claude,
                        tools,
                        Tempo(http, settings.coach_days),
                        settings.state_file,
                        today,
                        notify,
                        to_garmin,
                        lookback,
                        instruction,
                        runs,
                    )
                except Exception as exc:
                    health.failure = texts.PASS_FAILED(error=type(exc).__name__)
                    raise
                finally:
                    health.finished = datetime.now(UTC)
                    health.garmin = None if to_garmin is None else to_garmin.status
                return before, State.load(settings.state_file)

        def loop() -> None:
            while not stop.is_set():
                try:
                    run_pass()
                except Exception:  # IMAP down, ...: logged, next pass after the interval
                    logger.exception("pass failed")
                stop.wait(interval.total_seconds())

        server = app(build(settings.state_file, write, run_pass), settings.tokens, health, interval)
        passes = threading.Thread(target=loop, name="passes")
        passes.start()
        try:  # uvicorn stops on SIGTERM, then the loop ends its pass
            uvicorn.run(server, host="0.0.0.0", port=settings.port, log_level="warning")  # noqa: S104
        finally:
            stop.set()
            passes.join()


if __name__ == "__main__":
    main()
