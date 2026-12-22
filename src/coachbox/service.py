"""One pass: the new e-mails read by Claude, which saves or deletes their sessions with the MCP
tools (each change sent to Tempo at once), then Tempo brought up to date with what waits, then
Garmin (``coachbox.garmin``, best effort), then the runs Garmin has, linked to the sessions
(``coachbox.runs``, shown only); and a session saved or deleted in conversation (the same
tools), sent to Tempo at once, to Garmin at the next pass.

The state (a JSON file in the service's volume) keeps:
- ``read``: the e-mails Claude has read (its final answer valid); the others are read again at
  the next pass, in arrival order (a correction is never read before what it corrects), what
  their reading changed undone;
- ``sessions``: the structured sessions (``coachbox.session``), by external id: those the
  coach's e-mails now describe and those saved in conversation (a generated id; coachbox 0.5
  gave ``<Message-ID>#<number in the e-mail>``); a correction keeps the id, a cancellation
  removes it;
- ``said``: the sessions said in conversation (created there, or a coach's session saved
  there), which an e-mail never changes; the others come from the coach's e-mails;
- ``sent``: per external id, the last element sent to Tempo and whether Tempo has it;
- ``garmin``: per external id, the session's Garmin workout and calendar entry;
- ``runs``: per external id, the run of Garmin linked to the session, or None (its day passed
  without one);
- ``problems``: what the coach sent that did not reach the planning, in French for the user
  (each one notified once, ``notified``, its notification cleared once it is gone): an e-mail
  Claude could not read (until it is read), a session without a clear day or week, a session
  Tempo refused (until it accepts it or the session is removed) or refused to remove, Home
  Assistant's Garmin integration needing its owner (``garmin``).

Tempo receives what differs: a new or changed element (``create_event``; a change of
``COACHBOX_COACH_DAYS`` changes it too), a removed one (``delete_event``). Tempo unavailable:
the rest waits for the next pass. A refusal (422) is logged with Tempo's reason and not sent
again until the session changes. A session whose day is past is not sent; without a day, a
training is sent flexible in the week the coach states (not sent once that week is past), any
other session is not kept. A training with a day never starts before the end of the sessions
of its week on earlier days that Tempo has (``after``).
"""

import logging
import uuid
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Protocol

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field, field_validator

from coachbox import coach, garmin
from coachbox.claude import Claude, ClaudeUnavailableError
from coachbox.coach import Report
from coachbox.garmin import Scheduled, Sync
from coachbox.mail import Mail
from coachbox.notify import tag
from coachbox.runs import Run, Runs
from coachbox.session import Session
from coachbox.tempo import RefusedError, Tempo, TempoUnavailableError

logger = logging.getLogger(__name__)
LOOKBACK = timedelta(days=14)
"""E-mails searched: those received during the last 14 days, by default
(``COACHBOX_LOOKBACK_DAYS``)."""


class Sent(BaseModel):
    element: dict[str, Any]
    known: bool
    """Tempo has the element (accepted once, not deleted since)."""


class State(BaseModel):
    read: list[str] = []
    sessions: dict[str, Session] = {}
    sent: dict[str, Sent] = {}
    garmin: dict[str, Scheduled] = {}
    runs: dict[str, Run | None] = {}
    """The session's run (``coachbox.runs.link``); None: its day passed without one; absent:
    not known (yet)."""
    problems: dict[str, str] = {}
    """By e-mail (``<Message-ID>``) or session (external id): why it is not in the planning;
    ``garmin``: Home Assistant's Garmin integration needs its owner."""
    notified: dict[str, str] = {}
    """The problems already notified, with the reason notified (a new reason is notified)."""
    said: set[str] = set()
    """The sessions said in conversation; the others, all those of coachbox 0.5 and 0.6
    included, come from the coach's e-mails."""

    @field_validator("sessions", mode="before")
    @classmethod
    def _from_0_5(cls, sessions: Any) -> Any:
        """coachbox 0.5 kept Gemini's sessions: no ``blocks``, a ``replaces`` always null."""
        if not isinstance(sessions, dict):
            return sessions
        return {
            ref: {"blocks": []} | {k: v for k, v in s.items() if k != "replaces"}
            if isinstance(s, dict)
            else s
            for ref, s in sessions.items()
        }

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


def past(session: Session, today: date) -> bool:
    """Its day is past; without its day, its week."""
    if session.day is not None:
        return session.day < today
    return session.week is None or coach.monday(session.week) + timedelta(days=7) <= today


def deliver(state: State, tempo: Tempo, today: date, save: Callable[[], None]) -> dict[str, str]:
    """Bring Tempo up to date with ``state.sessions``, saving after each answer of Tempo
    (``TempoUnavailableError``: the rest waits). Returns Tempo's answer for each session sent:
    ``created``, ``updated``, ``unchanged``, ``proposed``, ``deleted``, ``kept``, ``absent`` or
    ``refused``."""
    answers: dict[str, str] = {}
    for ref in [ref for ref in state.sent if ref not in state.sessions]:
        state.problems.pop(ref, None)
        if state.sent[ref].known:
            try:
                answers[ref] = tempo.delete(ref)
                logger.info("coach session removed from Tempo: %s (%s)", ref, answers[ref])
            except RefusedError as exc:
                answers[ref] = "refused"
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
        if past(session, today):  # not sent, by design: no longer a problem either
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
        element = coach.element(ref, session, day, after, tempo.days)
        previous = state.sent.get(ref)
        if previous is not None and previous.element == element:
            continue
        try:
            answers[ref] = tempo.create(element)
            logger.info("coach session %s: %s", ref, answers[ref])
            known = True
            state.problems.pop(ref, None)
        except RefusedError as exc:
            answers[ref] = "refused"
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
    return answers


class ChangeError(ValueError):
    """A change asked in conversation that cannot be made, with its reason in French."""


class Outcome(BaseModel):
    """What a change made in conversation did, for the MCP tools."""

    id: str
    tempo: str | None
    """Tempo's answer now (``deliver``); None: nothing sent now (unchanged, past, Tempo
    unreachable)."""
    sent: dict[str, Any] | None
    """The element Tempo was last sent for this session, if any."""
    problem: str | None
    """Why the session is not (or not as saved) in the planning, in French."""
    changed: bool = Field(exclude=True)
    """Whether the call changed something (the tools' ``_meta`` ``lia/changed``): the session
    saved or deleted, whatever Tempo did with it, or what Tempo was sent."""


def save(
    path: Path,
    tempo: Tempo,
    today: date,
    session: Session,
    ref: str | None = None,
    mail_week: date | None = None,
) -> Outcome:
    """Save ``session`` (new, or replacing the session ``ref`` whole) and send it to Tempo at
    once, without preview (owner's decision of 21/12, #5). Raises ``ChangeError`` for a
    session the change may not touch (``_check``) or whose day (or week) is past: it would
    never reach the planning. Saved in conversation (``mail_week`` None), the session becomes
    the person's (``said``), even a coach's: the coach's next e-mail cannot undo their edit."""
    state = State.load(path)
    if ref is not None:
        _check(state, ref, mail_week)
    if past(session, today):
        raise ChangeError("Le jour de cette séance est passé : elle n'irait pas au planning.")
    ref = ref or uuid.uuid4().hex[:12]
    changed = state.sessions.get(ref) != session or (mail_week is None and ref not in state.said)
    state.sessions[ref] = session
    if mail_week is None:
        state.said.add(ref)
    return _deliver_now(state, path, tempo, today, ref, changed)


def delete(
    path: Path, tempo: Tempo, today: date, ref: str, mail_week: date | None = None
) -> Outcome:
    """Delete the session ``ref`` and remove it from Tempo at once (``ChangeError``: a session
    the change may not touch, ``_check``)."""
    state = State.load(path)
    _check(state, ref, mail_week)
    del state.sessions[ref]
    state.said.discard(ref)
    return _deliver_now(state, path, tempo, today, ref, changed=True)


def _check(state: State, ref: str, mail_week: date | None) -> None:
    """Raise ``ChangeError`` unless ``ref`` is known and, for the e-mail pass (``mail_week``:
    the Monday of the week of the e-mail it reads), a coach's session of that week or later.
    An e-mail is data, possibly misread or forged: it never changes what the person said in
    conversation, nor the history (an earlier week) that a removal would take from Tempo."""
    known = state.sessions.get(ref)
    if known is None:
        raise ChangeError(f"Séance inconnue : {ref}.")
    if mail_week is None:  # a conversation: every right
        return
    if ref in state.said:
        raise ChangeError(
            "Séance dite en conversation : un e-mail du coach ne peut ni la remplacer ni la "
            "supprimer."
        )
    when = known.day or known.week
    if when is None or when < mail_week:
        raise ChangeError(
            "Séance d'une semaine antérieure à celle de l'e-mail : un e-mail du coach ne peut ni "
            "la remplacer ni la supprimer."
        )


def _deliver_now(
    state: State, path: Path, tempo: Tempo, today: date, ref: str, changed: bool
) -> Outcome:
    """Save ``state`` (``changed``: its sessions changed), then bring Tempo up to date. A
    problem of ``ref`` is answered in the conversation: marked notified, never sent to Home
    Assistant as well."""
    before = dict(state.sent)
    state.save(path)
    answers: dict[str, str] = {}
    unreachable = None
    try:
        answers = deliver(state, tempo, today, lambda: state.save(path))
    except TempoUnavailableError as exc:
        logger.warning("%s: the rest waits for the next pass", exc)
        unreachable = f"Le planning est injoignable ({exc}) : la séance part à la prochaine passe."
    if ref in state.problems:
        state.notified[ref] = state.problems[ref]
    state.save(path)
    sent = state.sent.get(ref)
    return Outcome(
        id=ref,
        tempo=answers.get(ref),
        sent=None if sent is None else sent.element,
        problem=state.problems.get(ref) or unreachable,
        changed=changed or state.sent != before,
    )


class Notify(Protocol):
    """The phones (``coachbox.notify.Notifier``)."""

    def __call__(self, message: str, tag: str, url: str | None) -> None: ...

    def clear(self, tag: str) -> None: ...


def notify_problems(state: State, notify: Notify) -> None:
    """Notify each new problem (or new reason) once, tagged with its identity (``tag``): the
    Garmin integration's with the page that repairs it. Clear the notification of a problem
    that is gone. A failed call is retried at the next pass."""
    for ref, message in state.problems.items():
        if state.notified.get(ref) == message:
            continue
        try:
            notify(message, tag(ref), garmin.SETUP_URL if ref == garmin.PROBLEM else None)
        except Exception as exc:  # Home Assistant unreachable, ...: retried at the next pass
            logger.warning("notification failed: %s", type(exc).__name__)
            continue
        state.notified[ref] = message
    for ref in [ref for ref in state.notified if ref not in state.problems]:
        try:
            notify.clear(tag(ref))
        except Exception as exc:  # retried at the next pass
            logger.warning("clearing a notification failed: %s", type(exc).__name__)
            continue
        del state.notified[ref]


def run_once(
    mailbox: Mailbox,
    claude: Claude,
    tools: Callable[[date], MCPServer],
    tempo: Tempo,
    path: Path,
    today: date,
    notify: Notify | None = None,
    to_garmin: Sync | None = None,
    lookback: timedelta = LOOKBACK,
    instruction: str = coach.INSTRUCTION,
    runs: Runs | None = None,
) -> str | None:
    """Read the new e-mails with Claude, whose tools write the state and Tempo (stopping at the
    first e-mail it could not read), bring Tempo up to date with what waits, then Garmin with
    ``to_garmin`` (if given; it reads where Tempo placed the sessions; its outcome is its own
    ``status``), then notify the new problems with ``notify`` (if given), then link the runs
    of Garmin to the sessions with ``runs`` (if given; shown only). ``tools`` gives the pass's
    MCP server for an e-mail of the week of a Monday: it changes only the coach's sessions
    from that week on (``_check``). Returns what kept the pass from going through (in French,
    for ``/health``), None when nothing did; a mailbox failure raises."""
    failures: list[str] = []
    for mail in mailbox.fetch(today - lookback, today):
        before = State.load(path)
        if mail.id in before.read:
            continue
        try:
            # The Date header is the sender's: never let it reach before the window the mailbox
            # is read on (the server's own dates).
            week = max(coach.monday(mail.sent), coach.monday(today - lookback))
            report = claude.read(Report, instruction, coach.prompt(mail), tools(week))
        except ClaudeUnavailableError as exc:
            logger.warning("Claude: %s: the e-mail waits for the next pass", exc)
            state = _told_by_notification(before, path)
            # All or nothing: read again, the e-mail gives its sessions again, and Claude cannot
            # know the random ids its calls gave them. The delivery at the end of the pass
            # takes back from Tempo what they sent.
            state.sessions = before.sessions
            state.problems[mail.id] = (
                f"{_mail(mail)} : Claude n'a pas pu le lire. Il sera relu à la prochaine passe "
                f"(tant qu'il a moins de {lookback.days} jours) ; les e-mails suivants attendent."
            )
            state.save(path)
            failures.append(f"Claude n'a pas pu lire un e-mail du coach : {exc}.")
            break
        state = _told_by_notification(before, path)
        for number, title in enumerate(report.unclear, start=1):
            state.problems[f"{mail.id}#{number}"] = (
                f"{_mail(mail)} : la séance « {title} » n'a pas de jour clair ; elle n'est pas "
                "envoyée au planning."
            )
        state.read.append(mail.id)
        state.problems.pop(mail.id, None)
        state.save(path)
        logger.info(
            "coach e-mail read: %s (%d session(s) without a clear day)",
            mail.id,
            len(report.unclear),
        )
    state = State.load(path)
    try:
        deliver(state, tempo, today, lambda: state.save(path))
    except TempoUnavailableError as exc:
        logger.warning("%s: the rest waits for the next pass", exc)
        failures.append(f"Le planning est injoignable ({exc}).")
    if to_garmin is not None:
        to_garmin(state, today, lambda: state.save(path), tempo)
    if notify is not None:
        notify_problems(state, notify)
        state.save(path)
    if runs is not None:  # last: shown only, nothing waits for it
        runs(state, today, lambda: state.save(path))
    return " ".join(failures) or None


def _told_by_notification(before: State, path: Path) -> State:
    """The state as Claude's calls left it, except that what they met is not taken as told:
    Claude is not the user, who learns of it by a notification (a conversation marks it
    notified)."""
    state = State.load(path)
    state.notified = {
        ref: message
        for ref, message in state.notified.items()
        if before.notified.get(ref) == message
    }
    return state
