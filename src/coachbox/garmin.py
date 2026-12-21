"""Garmin Connect, through python-garminconnect 0.3.22 (owner's decision of 21/12, #1): each
session with its day becomes a running workout of the Garmin library, scheduled on that day in
the Garmin calendar, then sent to the watch. The library is unofficial (it acts as Garmin's
mobile app): Garmin may block it for a while, so the sending is best effort and never holds
back the session's save nor what Tempo receives.

- ``workout`` maps a structured session (``coachbox.session``, modelled on the library's typed
  workouts) onto a ``RunningWorkout``; ``day`` is the day it is scheduled on.
- ``Account`` logs in with the tokens kept in the state volume (``<state dir>/garmin``, written
  0600 by the library, which refreshes them) and, when they stop working, with the e-mail and
  password of the Docker secrets, without MFA: no one is there to type a code.
- ``Sync`` brings Garmin up to date at the end of each pass: the state keeps each session's
  workout and calendar entry (``Scheduled``), so a changed session updates its workout in place
  and moves it, a removed one is unscheduled and its workout deleted, never a duplicate.
- ``login`` is ``python -m coachbox garmin-login``, the login by hand (``docker exec -it``): the
  first one, and any that needs an MFA code. The password and the code are never written.
"""

import getpass
import itertools
import logging
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from garminconnect import Garmin, GarminConnectAuthenticationError, GarminConnectNotFoundError
from garminconnect.workout import (
    ConditionType,
    CustomHeartRateTarget,
    ExecutableStep,
    PaceTarget,
    RepeatGroup,
    RunningWorkout,
    SportType,
    StepType,
    TargetType,
    WorkoutSegment,
    create_repeat_group,
    pace_to_mps,
)
from pydantic import BaseModel

from coachbox.session import Session, Step, minutes

if TYPE_CHECKING:
    from coachbox.service import State

logger = logging.getLogger(__name__)

TOKENS = "garmin_tokens.json"
"""The library's token file, in the tokens directory."""
PROBLEM = "garmin"
"""The key of the login problem in the state's ``problems``."""
LOGIN = (
    "Garmin demande une connexion à la main (jetons refusés, ou code MFA) : lancer "
    "docker exec -it <conteneur coachbox> python -m coachbox garmin-login. Les séances "
    "partent ensuite à la passe suivante."
)

_STEP_TYPES = {
    "warmup": StepType.WARMUP,
    "interval": StepType.INTERVAL,
    "recovery": StepType.RECOVERY,
    "rest": StepType.REST,
    "cooldown": StepType.COOLDOWN,
    "other": StepType.OTHER,
}
_END = {
    "time": ConditionType.TIME,
    "distance": ConditionType.DISTANCE,
    "lap.button": ConditionType.LAP_BUTTON,
}
_NO_TARGET = {
    "workoutTargetTypeId": TargetType.NO_TARGET,
    "workoutTargetTypeKey": "no.target",
    "displayOrder": 1,
}


def day(session: Session) -> date | None:
    """The day the session is scheduled on in Garmin: its own day (a fixed session's date, a
    flexible one's suggested day). Waits for Tempo#42 to give instead the day Tempo placed a
    flexible session on. None (a training of a week, without its day): not sent."""
    return session.day


def _targets(step: Step) -> list[PaceTarget | CustomHeartRateTarget]:
    """Its pace (a speed range: the slowest pace is the lower limit), then its heart rate."""
    targets: list[PaceTarget | CustomHeartRateTarget] = []
    if step.pace is not None:
        slowest, fastest = (divmod(s, 60) for s in (step.pace.slowest, step.pace.fastest))
        targets.append(
            PaceTarget(
                lower_limit=pace_to_mps(*slowest, "km"), upper_limit=pace_to_mps(*fastest, "km")
            )
        )
    if step.heart_rate is not None:
        targets.append(
            CustomHeartRateTarget(lower_limit=step.heart_rate.low, upper_limit=step.heart_rate.high)
        )
    return targets


def _step(step: Step, order: int) -> ExecutableStep:
    if step.seconds is not None:
        end, value = "time", float(step.seconds)
    elif step.meters is not None:
        end, value = "distance", float(step.meters)
    else:
        end, value = "lap.button", None
    fields: dict[str, Any] = {"targetType": _NO_TARGET}
    names = [  # Garmin's first target, then its second one
        ("targetType", "targetValueOne", "targetValueTwo"),
        ("secondaryTargetType", "secondaryTargetValueOne", "secondaryTargetValueTwo"),
    ]
    targets = _targets(step)
    for rank, (target, (kind, one, two)) in enumerate(
        zip(targets, names[: len(targets)], strict=True), start=1
    ):
        fields |= {
            kind: {
                "workoutTargetTypeId": target.target_type,
                "workoutTargetTypeKey": target.target_type_key,
                "displayOrder": rank,
            },
            one: target.lower_limit,
            two: target.upper_limit,
        }
    number = _STEP_TYPES[step.type]
    return ExecutableStep(
        stepOrder=order,
        stepType={"stepTypeId": number, "stepTypeKey": step.type, "displayOrder": number},
        endCondition={
            "conditionTypeId": _END[end],
            "conditionTypeKey": end,
            "displayOrder": _END[end],
            "displayable": True,
        },
        endConditionValue=value,
        description=step.description or None,
        **fields,
    )


def workout(session: Session) -> RunningWorkout:
    """The session as a Garmin running workout: a block repeated once is its steps, more is a
    ``RepeatGroup``; each step and group numbered in order. A session without steps is one step
    (``other``) of its stated duration, else until the lap button."""
    order = itertools.count(1)
    steps: list[ExecutableStep | RepeatGroup] = []
    for block in session.blocks:
        if block.repeat == 1:
            steps += [_step(step, next(order)) for step in block.steps]
            continue
        group = next(order)
        inner: list[ExecutableStep | RepeatGroup] = [_step(s, next(order)) for s in block.steps]
        steps.append(create_repeat_group(block.repeat, inner, group))
    if not session.blocks:
        seconds = None if session.duration_minutes is None else session.duration_minutes * 60
        whole = Step(
            type="other", seconds=seconds, meters=None, pace=None, heart_rate=None, description=""
        )
        steps = [_step(whole, 1)]
    return RunningWorkout(
        workoutName=session.title,
        estimatedDurationInSecs=(minutes(session) or 0) * 60,
        workoutSegments=[
            WorkoutSegment(
                segmentOrder=1,
                sportType={"sportTypeId": SportType.RUNNING, "sportTypeKey": "running"},
                workoutSteps=steps,
            )
        ],
        description=session.notes or None,
    )


class Scheduled(BaseModel):
    """A session's Garmin workout, as the state keeps it."""

    workout_id: int
    workout: dict[str, Any]
    """The workout it was last sent (``RunningWorkout.to_dict``): a session that maps to
    another one changed."""
    schedule_id: int | None = None
    """Its entry in the Garmin calendar; None: not scheduled yet."""
    day: date | None = None
    """The day of ``schedule_id``."""


class Api(Protocol):
    """What coachbox calls on python-garminconnect's ``Garmin`` once logged in."""

    def upload_running_workout(self, workout: Any) -> dict[str, Any]: ...

    def update_workout(
        self, workout_id: int | str, workout_json: dict[str, Any] | str
    ) -> dict[str, Any]: ...

    def delete_workout(self, workout_id: int | str) -> Any: ...

    def schedule_workout(self, workout_id: int | str, date_str: str) -> dict[str, Any]: ...

    def reschedule_workout(self, scheduled_workout_id: int | str, cdate: str) -> Any: ...

    def unschedule_workout(self, scheduled_workout_id: int | str) -> Any: ...

    def send_scheduled_workouts_to_devices(self) -> Any: ...


class Link(Protocol):
    def configured(self) -> bool: ...

    def connect(self, credentials: bool) -> Api: ...


class LoginNeededError(Exception):
    """Garmin needs a login by hand: no tokens it accepts, and no unattended login (no
    secrets, a password refused, or an MFA code asked)."""


@dataclass
class Account:
    """The Garmin account: its tokens directory (in the state volume) and, optionally, its
    e-mail and password (Docker secrets) to log in again by itself."""

    tokens: Path
    email: str | None = None
    password: str | None = None

    def configured(self) -> bool:
        """Whether coachbox has a way in: the secrets, or tokens from a login by hand."""
        return bool(self.email and self.password) or (self.tokens / TOKENS).exists()

    def connect(self, credentials: bool) -> Api:
        """Log in with the tokens and, if they fail and ``credentials``, with the e-mail and
        password (the library then saves the new tokens). Raises ``LoginNeededError`` when
        Garmin needs a login by hand; any other exception: Garmin unavailable."""
        given = (self.email, self.password) if credentials else (None, None)
        client = Garmin(*given)  # no prompt_mfa: an MFA code asked is an authentication error
        try:
            client.login(str(self.tokens))
        except GarminConnectAuthenticationError as exc:
            raise LoginNeededError from exc
        return client


def login(
    account: Account,
    ask: Callable[[str], str] = input,
    ask_secret: Callable[[str], str] = getpass.getpass,
) -> None:
    """``python -m coachbox garmin-login``: log in by hand, the e-mail and password from the
    secrets, else asked (the password without echo), the MFA code asked if Garmin wants one.
    Only the tokens are written, in ``account.tokens``."""
    email = account.email or ask("Adresse e-mail Garmin : ")
    password = account.password or ask_secret("Mot de passe Garmin : ")
    client = Garmin(email, password, prompt_mfa=lambda: ask("Code MFA Garmin : "))
    try:
        client.login(str(account.tokens))
        client.client.dump(str(account.tokens))  # the library ignores a failed write
    except Exception as exc:
        raise SystemExit(f"Garmin : échec de la connexion ({type(exc).__name__}).") from exc
    print(f"Garmin : connecté, jetons enregistrés dans {account.tokens}.")


@dataclass
class Status:
    """Garmin's side of the passes, for ``/health``, which anyone may read: its messages never
    name a session (title, day, id) nor quote Garmin; the log does."""

    synced: datetime | None = None
    """When Garmin last matched the sessions (end of a pass with nothing left to send)."""
    error: str | None = None
    """The last thing that went wrong, in French (kept after a pass that went through)."""
    error_at: datetime | None = None

    def failed(self, message: str, now: datetime) -> None:
        self.error, self.error_at = message, now


def _reason(exc: Exception) -> str:
    """The HTTP status of a failed call, else the exception's name (never its text, which
    may quote what Garmin answered)."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return f"HTTP {status}" if status else type(exc).__name__


def _remove(api: Api, scheduled: Scheduled) -> None:
    """Unschedule then delete; already gone from Garmin: done."""
    if scheduled.schedule_id is not None:
        with suppress(GarminConnectNotFoundError):
            api.unschedule_workout(scheduled.schedule_id)
    with suppress(GarminConnectNotFoundError):
        api.delete_workout(scheduled.workout_id)


class Sync:
    """Brings Garmin up to date with the sessions at the end of a pass, best effort."""

    def __init__(self, account: Link) -> None:
        self.account = account
        self.status: Status | None = None
        """What ``/health`` says of Garmin; None: no account, nothing is sent."""
        self._told = False

    def __call__(self, state: "State", today: date, save: Callable[[], None]) -> None:
        """Send what changed since the last pass (``state.garmin``), saving after each answer
        of Garmin. A session whose day is past is left as it is. Logs in only when something is
        to be sent: Garmin unavailable, the rest waits for the next pass; a login needed by
        hand is a problem (``LOGIN``, notified once), and until it is gone only the tokens are
        tried (no MFA code sent at each pass, no refused password tried again)."""
        if not self.account.configured():
            if not self._told:
                logger.info(
                    "Garmin: no account (secrets coachbox_garmin_email and "
                    "coachbox_garmin_password, or tokens from garmin-login): nothing sent"
                )
                self._told = True
            self.status = None
            return
        status = self.status = self.status or Status()
        removed = [
            ref
            for ref in state.garmin
            if (session := state.sessions.get(ref)) is None or day(session) is None
        ]
        changed: list[tuple[str, date, RunningWorkout]] = []
        for ref, session in state.sessions.items():
            when = day(session)
            if when is None or when < today:
                continue
            made = workout(session)
            known = state.garmin.get(ref)
            if known is None or known.workout != made.to_dict() or known.day != when:
                changed.append((ref, when, made))
        if not removed and not changed:
            status.synced = datetime.now(UTC)
            return
        try:
            api = self.account.connect(credentials=PROBLEM not in state.problems)
        except LoginNeededError:
            logger.warning("Garmin needs a login by hand: python -m coachbox garmin-login")
            state.problems[PROBLEM] = LOGIN
            save()
            status.failed(LOGIN, datetime.now(UTC))
            return
        except Exception as exc:  # network, Garmin down or blocking: the next pass
            logger.warning(
                "Garmin unavailable (%s): the rest waits for the next pass", _reason(exc)
            )
            status.failed(
                f"Garmin est injoignable ({_reason(exc)}) : nouvel essai à la prochaine passe.",
                datetime.now(UTC),
            )
            return
        if state.problems.pop(PROBLEM, None) is not None:
            save()
        failures: list[str] = []
        for ref in removed:
            try:
                _remove(api, state.garmin[ref])
            except Exception as exc:
                logger.warning("Garmin: removing %s failed (%s)", ref, _reason(exc))
                failures.append(
                    f"Retrait d'une séance de Garmin impossible ({_reason(exc)}) : nouvel essai "
                    "à la prochaine passe ; la séance est dans le journal."
                )
                continue
            del state.garmin[ref]
            save()
            logger.info("Garmin: %s removed", ref)
        moved = False
        for ref, when, made in sorted(changed, key=lambda change: change[1]):
            try:
                moved |= self._send(api, state, ref, when, made, save)
            except Exception as exc:
                logger.warning("Garmin: sending %s (%s) failed (%s)", ref, when, _reason(exc))
                failures.append(
                    f"Envoi d'une séance à Garmin impossible ({_reason(exc)}) : nouvel essai à "
                    "la prochaine passe ; la séance est dans le journal."
                )
        if moved:
            try:
                api.send_scheduled_workouts_to_devices()
            except Exception as exc:
                logger.warning("Garmin: sending to the watch failed (%s)", _reason(exc))
                failures.append(
                    f"Envoi des entraînements à la montre impossible ({_reason(exc)}) ; ils sont "
                    "dans le calendrier Garmin."
                )
        if failures:
            status.failed(failures[-1], datetime.now(UTC))
        else:
            status.synced = datetime.now(UTC)

    @staticmethod
    def _send(
        api: Api,
        state: "State",
        ref: str,
        when: date,
        made: RunningWorkout,
        save: Callable[[], None],
    ) -> bool:
        """Create or update the workout of ``ref``, then schedule or move it to ``when``, saving
        after each step (a failure half-way never uploads it twice). Returns whether the
        calendar changed."""
        built = made.to_dict()
        known = state.garmin.get(ref)
        moved = False
        if known is None:
            known = Scheduled(
                workout_id=api.upload_running_workout(made)["workoutId"], workout=built
            )
            state.garmin[ref] = known
            save()
            logger.info("Garmin: %s created (workout %d)", ref, known.workout_id)
        elif known.workout != built:
            api.update_workout(known.workout_id, built)  # in place: its schedules stay valid
            known.workout = built
            moved = True
            save()
            logger.info("Garmin: %s updated", ref)
        if known.schedule_id is None:
            scheduled = api.schedule_workout(known.workout_id, when.isoformat())
            known.schedule_id, known.day = scheduled["workoutScheduleId"], when
            moved = True
            save()
            logger.info("Garmin: %s scheduled on %s", ref, when)
        elif known.day != when:
            api.reschedule_workout(known.schedule_id, when.isoformat())
            known.day = when
            moved = True
            save()
            logger.info("Garmin: %s moved to %s", ref, when)
        return moved
