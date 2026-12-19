"""One pass: the new e-mails read by Gemini, then Tempo brought up to date.

The state (a JSON file in the service's volume) keeps:
- ``read``: the e-mails Gemini has read (a valid answer); the others are read again at the next
  pass, in arrival order (a correction is never read before what it corrects);
- ``sessions``: the coach's sessions as his e-mails now describe them, by external id
  (``<Message-ID>#<number in the e-mail>``; a correction keeps the id, a cancellation removes
  it);
- ``sent``: per external id, the last element sent to Tempo and whether Tempo has it;
- ``problems``: what the coach sent that did not reach the planning, in French for the user
  (each one notified once, ``notified``): an e-mail Gemini could not read (until it is read),
  a session without a clear day or week, a session Tempo refused (until it accepts it or the
  session is removed) or refused to remove.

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
    problems: dict[str, str] = {}
    """By e-mail (``<Message-ID>``) or session (external id): why it is not in the planning."""
    notified: dict[str, str] = {}
    """The problems already notified, with the reason notified (a new reason is notified)."""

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


def _mail(mail: Mail) -> str:
    return f"E-mail du coach du {mail.sent:%d/%m} « {mail.subject} »"


def _session(session: Session) -> str:
    when = session.day or session.week
    week = "semaine du " if session.day is None else ""
    return f"Séance du coach « {session.title} » ({week}{when:%d/%m})"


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
            missing = "pas de jour clair" if session.kind == "race" else "ni jour ni semaine claire"
            state.problems[f"{mail.id}#{number}"] = (
                f"{_mail(mail)} : la séance « {session.title} » n'a {missing} ; elle n'est pas "
                "envoyée au planning."
            )
            continue
        state.sessions[session.replaces or f"{mail.id}#{number}"] = session.model_copy(
            update={"replaces": None}
        )
    state.read.append(mail.id)
    state.problems.pop(mail.id, None)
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
        state.problems.pop(ref, None)
        if state.sent[ref].known:
            try:
                tempo.delete(ref)
                logger.info("coach session removed from Tempo: %s", ref)
            except RefusedError as exc:
                logger.warning("Tempo refused to remove %s: %s", ref, exc)
                title = state.sent[ref].element.get("title")
                state.problems[ref] = (
                    f"Séance du coach « {title} » : le planning a refusé de la retirer ({exc})."
                )
        del state.sent[ref]
        save()
    dated = sorted((s.day, ref) for ref, s in state.sessions.items() if s.day is not None)
    weekly = [(s.week, ref) for ref, s in state.sessions.items() if s.day is None and s.week]
    for day, ref in dated + weekly:
        session = state.sessions[ref]
        past = (
            coach.monday(day) + timedelta(days=7) <= today if session.day is None else day < today
        )
        if past:  # not sent, by design: no longer a problem either
            if state.problems.pop(ref, None) is not None:
                save()
            continue
        if session.day is None:  # a training of the week the coach states
            after: list[str] = []
        else:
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
            state.problems.pop(ref, None)
        except RefusedError as exc:
            logger.warning("Tempo refused %s: %s", ref, exc)
            known = previous is not None and previous.known
            state.problems[ref] = (
                f"{_session(session)} : le planning a refusé sa modification ({exc}) ; il garde "
                "la version d'avant."
                if known
                else f"{_session(session)} : le planning l'a refusée ({exc})."
            )
        state.sent[ref] = Sent(element=element, known=known)
        save()


def notify_problems(state: State, notify: Callable[[str], None]) -> None:
    """Notify each new problem (or new reason) once; a failed notification is retried at the
    next pass."""
    for ref, message in state.problems.items():
        if state.notified.get(ref) == message:
            continue
        try:
            notify(message)
        except Exception as exc:  # Home Assistant unreachable, ...: retried at the next pass
            logger.warning("notification failed: %s", type(exc).__name__)
            continue
        state.notified[ref] = message
    state.notified = {ref: m for ref, m in state.notified.items() if ref in state.problems}


def run_once(
    mailbox: Mailbox,
    gemini: Gemini,
    tempo: Tempo,
    path: Path,
    today: date,
    notify: Callable[[str], None] | None = None,
) -> str | None:
    """Read the new e-mails (stopping at the first Gemini failure), update Tempo, then notify
    the new problems with ``notify`` (if given). Returns what kept the pass from going through
    (in French, for ``/health``), None when nothing did; a mailbox failure raises."""
    failures: list[str] = []
    state = State.load(path)
    for mail in mailbox.fetch(today - LOOKBACK, today):
        if mail.id in state.read:
            continue
        try:
            read(state, mail, gemini)
        except GeminiUnavailableError as exc:
            logger.warning("%s: the e-mail waits for the next pass", exc)
            state.problems[mail.id] = (
                f"{_mail(mail)} : Gemini n'a pas pu le lire. Il sera relu à la prochaine passe "
                "(tant qu'il a moins de 14 jours) ; les e-mails suivants attendent."
            )
            failures.append("Gemini n'a pas pu lire un e-mail du coach.")
            state.save(path)
            break
        state.save(path)
    try:
        deliver(state, tempo, today, lambda: state.save(path))
    except TempoUnavailableError as exc:
        logger.warning("%s: the rest waits for the next pass", exc)
        failures.append(f"Le planning est injoignable ({exc}).")
    if notify is not None:
        notify_problems(state, notify)
        state.save(path)
    return " ".join(failures) or None
