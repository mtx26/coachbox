"""Garmin Connect, through Home Assistant's Garmin Connect integration (owner's decision of
21/12, #1): each session with its day becomes a Garmin running workout, scheduled in the Garmin
calendar on the day Tempo placed it on (the coach's days are preferences); Garmin's own
calendar sync brings it to the watch. The owner adds their Garmin account in Home Assistant,
which keeps its tokens and asks for a new login when Garmin wants one; coachbox calls the
integration's workout services with its Home Assistant token. The sending is best effort: it
never holds back the session's save nor what Tempo receives.

- ``workout`` maps a structured session (``coachbox.session``, modelled on python-garminconnect's
  typed workouts, whose JSON the integration takes) onto a ``RunningWorkout``; ``day`` is the day
  it is scheduled on.
- ``Sync`` brings Garmin up to date at the end of each pass, once it has read where Tempo placed
  the sessions: the state keeps each session's workout and calendar entry (``Scheduled``), so a
  changed session updates its workout in place and moves it (Tempo moved it too), a removed one
  has its workout deleted, never a duplicate.
"""

import itertools
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, tzinfo
from typing import TYPE_CHECKING, Any

import httpx2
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
from coachbox.tempo import NotAllowedError, RefusedError, Tempo

if TYPE_CHECKING:
    from coachbox.service import State

logger = logging.getLogger(__name__)

DOMAIN = "garmin_connect"
"""The integration (cyberjunky/home-assistant-garmin_connect, 3.1.3)."""
PROBLEM = "garmin"
"""The key of the integration's problem in the state's ``problems``."""
SETUP = (
    "L'intégration Garmin Connect de Home Assistant demande une action (compte à reconnecter, "
    "ou intégration non configurée ou non chargée) : Paramètres > Appareils et services > "
    "Garmin Connect. Les séances partent ensuite vers Garmin à la passe suivante."
)
SETUP_URL = "/config/integrations/integration/garmin_connect"
"""Home Assistant's page of the integration, which the notification of ``SETUP`` opens."""
_RELOGIN = ("re-login required", "Not authenticated")
"""How the integration's error says that Garmin refused its tokens (ha-garmin 0.2.2)."""
_GONE = "failed: 404"
"""How the integration's error ends when Garmin has no such workout or calendar entry."""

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


def day(session: Session, placed: date | None) -> date | None:
    """The day the session is scheduled on in Garmin: the day Tempo placed it on (``placed``;
    a fixed session: its own), else its own day (a flexible one's suggested day), until Tempo
    places it or can say where (Tempo#42). None (a training of a week, without its day): not
    sent."""
    return None if session.day is None else placed or session.day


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


class ServiceError(Exception):
    """Home Assistant answered a service call with an error: its HTTP status and its message
    (for the log only: it may quote Garmin)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status, self.message = status, message


class OwnerNeededError(ServiceError):
    """The integration cannot work until its owner acts in Home Assistant: Home Assistant
    refused the call with its reason (no account, integration not loaded, several accounts),
    or Garmin refused the integration's tokens."""


@dataclass
class Status:
    """Garmin's side of the passes, for ``/health``, which anyone may read: its messages never
    name a session (title, day, id) nor quote Home Assistant or Garmin; the log does."""

    synced: datetime | None = None
    """When Garmin last matched the sessions (end of a pass with nothing left to send)."""
    error: str | None = None
    """The last thing that went wrong, in French (kept after a pass that went through)."""
    error_at: datetime | None = None

    def failed(self, message: str, now: datetime) -> None:
        self.error, self.error_at = message, now


def _reason(exc: Exception) -> str:
    """The HTTP status of a failed call, else the exception's name (never its text)."""
    if isinstance(exc, ServiceError):
        return f"HTTP {exc.status}"
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return f"HTTP {status}" if status else type(exc).__name__


class Sync:
    """Brings Garmin up to date with the sessions at the end of a pass, best effort."""

    def __init__(self, http: httpx2.Client, timeout: float, tz: tzinfo) -> None:
        """``http``: a client with Home Assistant's base URL and the ``Authorization`` header
        (a long-lived access token; the workout services need no administrator). ``timeout``:
        the seconds a service call may take (``COACHBOX_GARMIN_TIMEOUT``). ``tz``: Tempo's
        timezone (``COACHBOX_TIMEZONE``), that of the days Tempo places the sessions on."""
        self._http = http
        self._timeout = timeout
        self._tz = tz
        self.status: Status | None = None
        """What ``/health`` says of Garmin; None: no integration loaded, nothing is sent."""
        self._told = False
        self._unplaced: str | None = None
        """Why Tempo could not say where it placed the sessions, once logged."""

    def __call__(self, state: "State", today: date, save: Callable[[], None], tempo: Tempo) -> None:
        """Send what changed since the last pass (``state.garmin``), saving after each answer,
        each session on the day ``tempo`` placed it on (``day``). A session whose day is past
        is left as it is. Without the integration in Home Assistant, nothing is sent (said once
        in the log). Home Assistant or Garmin unavailable: the rest waits for the next pass. An
        integration that needs its owner is a problem (``SETUP``, notified once) until a pass
        goes without it."""
        try:
            loaded = self._loaded()
        except Exception as exc:  # network, Home Assistant restarting, token refused
            logger.warning("Garmin: Home Assistant unavailable (%s): nothing sent", _reason(exc))
            self.status = self.status or Status()
            self.status.failed(
                f"Appel à Home Assistant impossible ({_reason(exc)}) : nouvel essai à la "
                "prochaine passe.",
                datetime.now(UTC),
            )
            return
        if not loaded:
            if not self._told:
                logger.info(
                    "Garmin: Home Assistant has no %s integration loaded: nothing sent", DOMAIN
                )
                self._told = True
            self.status = None
            _problem(state, save, None)
            return
        self._told = False
        status = self.status = self.status or Status()
        placed = self._placed(tempo, state)
        try:
            failures = self._send_all(state, today, save, placed)
        except OwnerNeededError as exc:
            logger.warning("Garmin: the integration needs its owner in Home Assistant (%s)", exc)
            _problem(state, save, SETUP)
            status.failed(SETUP, datetime.now(UTC))
            return
        _problem(state, save, None)
        if failures:
            status.failed(failures[-1], datetime.now(UTC))
        else:
            status.synced = datetime.now(UTC)

    def _placed(self, tempo: Tempo, state: "State") -> dict[str, date]:
        """Where Tempo placed the sessions (``Tempo.placed``). Tempo refusing the read (before
        Tempo#42): none, each session on its own day. Tempo unreachable or its answer not
        understood: the days the sessions have in Garmin, so that none goes back to its own day
        and forth again; one never scheduled goes on its own day. Said once in the log for each
        cause, never in ``/health`` nor notified (expected until Tempo#42 is published)."""
        try:
            placed = tempo.placed(self._tz)
        except Exception as exc:
            refused = isinstance(exc, RefusedError | NotAllowedError)
            cause = f"{type(exc).__name__}: {exc}"
            if cause != self._unplaced:
                then = "each on its own day" if refused else "Garmin keeps the days it has"
                logger.info(
                    "Garmin: where Tempo placed the sessions is unknown (%s): %s", cause, then
                )
                self._unplaced = cause
            if refused:
                return {}
            return {ref: known.day for ref, known in state.garmin.items() if known.day is not None}
        self._unplaced = None
        return placed

    def _send_all(
        self, state: "State", today: date, save: Callable[[], None], placed: dict[str, date]
    ) -> list[str]:
        """Remove, then create or change; one session's failure never stops the others.
        ``placed``: where Tempo placed the sessions. Returns the failures, in French;
        ``OwnerNeededError``: all would fail."""
        removed = [
            ref
            for ref in state.garmin
            if (session := state.sessions.get(ref)) is None or day(session, placed.get(ref)) is None
        ]
        changed: list[tuple[str, date, dict[str, Any]]] = []
        for ref, session in state.sessions.items():
            when = day(session, placed.get(ref))
            if when is None or when < today:
                continue
            built = workout(session).to_dict()
            known = state.garmin.get(ref)
            if known is None or known.workout != built or known.day != when:
                changed.append((ref, when, built))
        failures: list[str] = []
        for ref in removed:
            try:
                self._done_if_gone("delete_workout", {"workout_id": state.garmin[ref].workout_id})
            except OwnerNeededError:
                raise
            except Exception as exc:
                logger.warning("Garmin: removing %s failed (%s: %s)", ref, type(exc).__name__, exc)
                failures.append(
                    f"Retrait d'une séance de Garmin impossible ({_reason(exc)}) : nouvel essai "
                    "à la prochaine passe ; la séance est dans le journal."
                )
                continue
            del state.garmin[ref]  # its calendar entries went with it
            save()
            logger.info("Garmin: %s removed", ref)
        for ref, when, built in sorted(changed, key=lambda change: change[1]):
            try:
                self._send(state, ref, when, built, save)
            except OwnerNeededError:
                raise
            except Exception as exc:
                logger.warning(
                    "Garmin: sending %s (%s) failed (%s: %s)", ref, when, type(exc).__name__, exc
                )
                failures.append(
                    f"Envoi d'une séance à Garmin impossible ({_reason(exc)}) : nouvel essai à "
                    "la prochaine passe ; la séance est dans le journal."
                )
        return failures

    def _send(
        self,
        state: "State",
        ref: str,
        when: date,
        built: dict[str, Any],
        save: Callable[[], None],
    ) -> None:
        """Create or update the workout of ``ref``, then schedule it on ``when`` (unscheduled
        from its former day first), saving after each answer: a failure half-way never creates
        it twice. Created, then scheduled by a second call: the workout id is saved in
        between."""
        known = state.garmin.get(ref)
        if known is None:
            answer = self._call("create_workout", {"workout": built}, answer=True)
            known = state.garmin[ref] = Scheduled(workout_id=answer["workout_id"], workout=built)
            save()
            logger.info("Garmin: %s created (workout %d)", ref, known.workout_id)
        elif known.workout != built:
            self._call("update_workout", {"workout_id": known.workout_id, "workout": built})
            known.workout = built  # in place: its calendar entries stay
            save()
            logger.info("Garmin: %s updated", ref)
        if known.schedule_id is not None and known.day != when:
            self._done_if_gone("unschedule_workout", {"schedule_id": known.schedule_id})
            known.schedule_id, known.day = None, None
            save()
        if known.schedule_id is None:
            answer = self._call(
                "schedule_workout",
                {"workout_id": known.workout_id, "date": when.isoformat()},
                answer=True,
            )
            known.schedule_id, known.day = answer["schedule_id"], when
            save()
            logger.info("Garmin: %s scheduled on %s", ref, when)

    def _loaded(self) -> bool:
        """Whether Home Assistant has the integration loaded (``/api/config``'s components):
        it registers its services then, even when its account needs its owner."""
        response = self._http.get("/api/config")
        response.raise_for_status()
        return DOMAIN in response.json()["components"]

    def _call(self, service: str, data: dict[str, Any], answer: bool = False) -> dict[str, Any]:
        """Call ``garmin_connect.<service>``; ``answer``: return its response. Raises
        ``OwnerNeededError``, ``ServiceError`` (Home Assistant answered an error) or
        ``httpx2.HTTPError``."""
        url = f"/api/services/{DOMAIN}/{service}" + ("?return_response" if answer else "")
        response = self._http.post(url, json=data, timeout=self._timeout)
        if response.is_success:
            return dict(response.json()["service_response"]) if answer else {}
        try:  # Home Assistant's errors with a reason: {"message": ...}
            message: str | None = str(response.json()["message"])
        except (ValueError, KeyError, TypeError):
            message = None  # a plain 400: no such service, or data its schema refused
        if message is None:
            raise ServiceError(response.status_code, response.text)
        # 400 with a reason: a ServiceValidationError, the integration's account to set up.
        if response.status_code == 400 or any(text in message for text in _RELOGIN):
            raise OwnerNeededError(response.status_code, message)
        raise ServiceError(response.status_code, message)

    def _done_if_gone(self, service: str, data: dict[str, Any]) -> None:
        """A removal: already gone from Garmin (the owner removed it there) is done."""
        try:
            self._call(service, data)
        except ServiceError as exc:
            if not exc.message.endswith(_GONE):
                raise


def _problem(state: "State", save: Callable[[], None], message: str | None) -> None:
    """Set (``message``) or clear the integration's problem, saving when it changes."""
    if state.problems.get(PROBLEM) == message:
        return
    if message is None:
        del state.problems[PROBLEM]
    else:
        state.problems[PROBLEM] = message
    save()
