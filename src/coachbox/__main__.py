"""coachbox process: one pass every 30 minutes until SIGTERM (``python -m coachbox``), and the
HTTP server on port 8000 (``coachbox.server``): ``/health``, and the MCP server for each client
with its own token (Lia, claude.ai through the MCP gate), whose changes run one at a time with
the passes. The problems are notified through Home Assistant when it is configured.

Configuration: environment variables ``COACHBOX_*`` and Docker secrets mounted in
``/run/secrets`` (file ``coachbox_<field>``), README « Configuration ».
"""

import logging
import signal
import threading
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Self
from zoneinfo import ZoneInfo

import httpx2
import uvicorn
from pydantic import AwareDatetime, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from coachbox.gemini import Gemini, client
from coachbox.mail import Mailbox
from coachbox.notify import Notifier
from coachbox.server import Health, app, build
from coachbox.service import Outcome, run_once
from coachbox.tempo import Tempo

logger = logging.getLogger("coachbox")
SECRETS_DIR = Path("/run/secrets")
INTERVAL = timedelta(minutes=30)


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
    sender: str
    """The coach's address: the ONLY sender whose e-mails are read (exact address)."""
    authserv_id: str
    """authserv-id of the user's receiving server (first word of its ``Authentication-Results``
    header, e.g. ``mx.google.com``): only its verdict is trusted."""
    tempo_url: str
    """Tempo's API, e.g. ``http://api:8000``."""
    tempo_token: SecretStr
    """Docker secret ``coachbox_tempo_token``: Tempo's API token."""
    vertex_project_id: str
    vertex_region: str = "global"
    gcp_credentials_file: Path = SECRETS_DIR / "coachbox_gcp_credentials"
    """Service-account JSON key with the Vertex AI User role (Docker secret)."""
    gemini_model: str = "gemini-3.5-flash-lite"
    timezone: str = "Europe/Brussels"
    """Tempo's timezone: the day that is « today » (past sessions are not sent) and the day of
    an e-mail."""
    state_file: Path = Path("/state/state.json")
    lia_token: SecretStr | None = None
    """Docker secret ``coachbox_lia_token``, optional: Lia's token for the MCP server."""
    claude_token: SecretStr | None = None
    """Docker secret ``coachbox_claude_token``, optional: claude.ai's token for the MCP server,
    held by the home's MCP gate (infrastructure#10)."""
    ha_url: str | None = None
    """Optional, Home Assistant's URL, e.g. ``http://homeassistant:8123``: with
    ``ha_notify_token``, each problem is notified once through its ``script.notifier``."""
    ha_notify_token: SecretStr | None = None
    """Docker secret ``coachbox_ha_notify_token``, optional: a long-lived access token of Home
    Assistant."""
    since: AwareDatetime | None = None
    """Optional, ISO 8601 with its offset: an e-mail sent before (``Date`` header) is never
    read, e.g. the deployment of the Tempo that stopped reading them (README « Passage depuis
    Tempo »)."""

    @model_validator(mode="after")
    def _tokens(self) -> Self:
        if secret(self.lia_token) and secret(self.lia_token) == secret(self.claude_token):
            # One token per client: each can be revoked alone.
            raise ValueError("lia_token and claude_token must differ")
        return self


def secret(value: SecretStr | None) -> str | None:
    """The secret as clients read it (stripped); empty: not set."""
    return (value.get_secret_value().strip() or None) if value else None


def main() -> None:  # pragma: no cover - process loop, the pass is tested
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = Settings()
    tz = ZoneInfo(settings.timezone)
    mailbox = Mailbox(
        settings.imap_host,
        settings.imap_user,
        settings.imap_password.get_secret_value(),
        settings.sender,
        settings.authserv_id,
        tz,
        mailbox=settings.imap_mailbox,
        cutoff=settings.since,
    )
    gemini = Gemini(
        client(settings.vertex_project_id, settings.vertex_region, settings.gcp_credentials_file),
        settings.gemini_model,
    )
    stop = threading.Event()
    # Also with the server: uvicorn calls these handlers back when it stops on a signal.
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    lock = threading.Lock()  # one pass or change at a time: the loop's, or a client's
    health = Health()
    headers = {"Authorization": f"Bearer {settings.tempo_token.get_secret_value()}"}
    with ExitStack() as stack:
        http = stack.enter_context(
            httpx2.Client(base_url=settings.tempo_url, headers=headers, timeout=60.0)
        )
        notify = None
        ha_token = secret(settings.ha_notify_token)
        if settings.ha_url and ha_token:
            notify = Notifier(
                stack.enter_context(
                    httpx2.Client(
                        base_url=settings.ha_url,
                        headers={"Authorization": f"Bearer {ha_token}"},
                        timeout=30.0,
                    )
                )
            )

        def run_pass() -> None:
            with lock:
                today = datetime.now(tz).date()
                try:
                    health.failure = run_once(
                        mailbox, gemini, Tempo(http), settings.state_file, today, notify
                    )
                except Exception as exc:
                    health.failure = f"La passe a échoué ({type(exc).__name__})."
                    raise
                finally:
                    health.finished = datetime.now(UTC)

        def write(work: Callable[[Tempo, date], Outcome]) -> Outcome:
            with lock:
                return work(Tempo(http), datetime.now(tz).date())

        def loop() -> None:
            while not stop.is_set():
                try:
                    run_pass()
                except Exception:  # IMAP down, ...: logged, next pass in 30 minutes
                    logger.exception("pass failed")
                stop.wait(INTERVAL.total_seconds())

        clients = {"lia": secret(settings.lia_token), "claude": secret(settings.claude_token)}
        tokens = {name: token for name, token in clients.items() if token}
        server = app(build(settings.state_file, run_pass, write), tokens, health, INTERVAL)
        passes = threading.Thread(target=loop, name="passes")
        passes.start()
        try:  # uvicorn stops on SIGTERM, then the loop ends its pass
            uvicorn.run(server, host="0.0.0.0", port=8000, log_level="warning")  # noqa: S104
        finally:
            stop.set()
            passes.join()


if __name__ == "__main__":
    main()
