"""One pass: the new e-mails read by Gemini, then Tempo brought up to date.

The state (a JSON file in the service's volume) keeps:
- ``read``: the e-mails Gemini has read (a valid answer); the others are read again at the next
  pass, in arrival order (a correction is never read before what it corrects);
- ``sessions``: the coach's sessions as his e-mails now describe them, by external id
  (``<Message-ID>#<number in the e-mail>``; a correction keeps the id, a cancellation removes
  it);
- ``sent``: per external id, the last element sent to Tempo and whether Tempo has it.

Tempo receives what differs: a new or changed element (``create_event``), a removed one
(``delete_event``). Tempo unavailable: the rest waits for the next pass. A refusal (422) is
logged with Tempo's reason and not sent again until the session changes. A session whose day
is past is not sent; without a day, a training is sent flexible in the week the coach states
(not sent once that week is past), any other session is not kept. A training with a day never
starts before the end of the sessions of its week on earlier days that Tempo has (``after``).
"""

import logging
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

from coachbox import coach
from coachbox.coach import Reading, Session
from coachbox.gemini import Gemini, GeminiUnavailableError
from coachbox.mail import Mail
from coachbox.tempo import RefusedError, Tempo, TempoUnavailableError

logger = logging.getLogger(__name__)
LOOKBACK = timedelta(days=14)
"""E-mails searched: those received during the last 14 days."""


class Sent(BaseModel):
    element: dict[str, Any]
    known: bool
    """Tempo has the element (accepted once, not deleted since)."""


class State(BaseModel):
    read: list[str] = []
    sessions: dict[str, Session] = {}
    sent: dict[str, Sent] = {}

    @classmethod
    def load(cls, path: Path) -> "State":
        return cls.model_validate_json(path.read_bytes()) if path.exists() else cls()

    def save(self, path: Path) -> None:
        """Written whole then renamed: a stop never leaves half a file."""
        draft = path.with_suffix(".tmp")
        draft.write_text(self.model_dump_json(indent=1), encoding="utf-8")
        draft.replace(path)


class Mailbox(Protocol):
    def fetch(self, since: date, today: date) -> list[Mail]: ...


def read(state: State, mail: Mail, gemini: Gemini) -> None:
    """Apply the coach's ``mail`` to ``state.sessions`` (raises ``GeminiUnavailableError``
    without changing anything)."""
    start = coach.monday(mail.sent)
    known = {
        ref: s
        for ref, s in state.sessions.items()
        if (when := s.day or s.week) is not None and when >= start
    }
    reading = gemini.read(Reading, coach.INSTRUCTION, coach.prompt(mail, known), known)
    for ref in reading.cancelled:
        state.sessions.pop(ref, None)
    for number, session in enumerate(reading.sessions, start=1):
        if session.day is None and (session.week is None or session.kind == "race"):
            logger.warning("coach session without a clear day (or week), not sent: %s", mail.id)
            continue
        state.sessions[session.replaces or f"{mail.id}#{number}"] = session.model_copy(
            update={"replaces": None}
        )
    state.read.append(mail.id)
    logger.info(
        "coach e-mail read: %s (%d session(s), %d cancelled)",
        mail.id,
        len(reading.sessions),
        len(reading.cancelled),
    )


def deliver(state: State, tempo: Tempo, today: date, save: Callable[[], None]) -> None:
    """Bring Tempo up to date with ``state.sessions``, saving after each answer of Tempo
    (``TempoUnavailableError``: the rest waits)."""
    for ref in [ref for ref in state.sent if ref not in state.sessions]:
        if state.sent[ref].known:
            try:
                tempo.delete(ref)
                logger.info("coach session removed from Tempo: %s", ref)
            except RefusedError as exc:
                logger.warning("Tempo refused to remove %s: %s", ref, exc)
        del state.sent[ref]
        save()
    dated = sorted((s.day, ref) for ref, s in state.sessions.items() if s.day is not None)
    weekly = [(s.week, ref) for ref, s in state.sessions.items() if s.day is None and s.week]
    for day, ref in dated + weekly:
        session = state.sessions[ref]
        if session.day is None:  # a training of the week the coach states
            if coach.monday(day) + timedelta(days=7) <= today:
                continue
            after: list[str] = []
        else:
            if day < today:
                continue
            after = [
                other
                for earlier, other in dated
                if coach.monday(earlier) == coach.monday(day)
                and earlier < day
                and (sent := state.sent.get(other)) is not None
                and sent.known
            ]
        element = coach.element(ref, session, day, after)
        previous = state.sent.get(ref)
        if previous is not None and previous.element == element:
            continue
        try:
            logger.info("coach session %s: %s", ref, tempo.create(element))
            known = True
        except RefusedError as exc:
            logger.warning("Tempo refused %s: %s", ref, exc)
            known = previous is not None and previous.known
        state.sent[ref] = Sent(element=element, known=known)
        save()


def run_once(mailbox: Mailbox, gemini: Gemini, tempo: Tempo, path: Path, today: date) -> None:
    """Read the new e-mails (stopping at the first Gemini failure), then update Tempo."""
    state = State.load(path)
    for mail in mailbox.fetch(today - LOOKBACK, today):
        if mail.id in state.read:
            continue
        try:
            read(state, mail, gemini)
        except GeminiUnavailableError as exc:
            logger.warning("%s: the e-mail waits for the next pass", exc)
            break
        state.save(path)
    try:
        deliver(state, tempo, today, lambda: state.save(path))
    except TempoUnavailableError as exc:
        logger.warning("%s: the rest waits for the next pass", exc)
