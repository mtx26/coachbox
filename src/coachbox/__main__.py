"""coachbox process: one pass every 30 minutes until SIGTERM (``python -m coachbox``).

Configuration: environment variables ``COACHBOX_*`` and Docker secrets mounted in
``/run/secrets`` (file ``coachbox_<field>``), README « Configuration ».
"""

import logging
import signal
import threading
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2
from pydantic import AwareDatetime, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from coachbox.gemini import Gemini, client
from coachbox.mail import Mailbox
from coachbox.service import run_once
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
    since: AwareDatetime | None = None
    """Optional, ISO 8601 with its offset: an e-mail sent before (``Date`` header) is never
    read, e.g. the deployment of the Tempo that stopped reading them (README « Passage depuis
    Tempo »)."""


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
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    headers = {"Authorization": f"Bearer {settings.tempo_token.get_secret_value()}"}
    with httpx2.Client(base_url=settings.tempo_url, headers=headers, timeout=60.0) as http:
        while not stop.is_set():
            try:
                today = datetime.now(tz).date()
                run_once(mailbox, gemini, Tempo(http), settings.state_file, today)
            except Exception:  # IMAP or Tempo down, ...: logged, next pass in 30 minutes
                logger.exception("pass failed")
            stop.wait(INTERVAL.total_seconds())


if __name__ == "__main__":
    main()
