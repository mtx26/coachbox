"""The runs done (#8; owner's decision of 22/12: shown to Lia and claude.ai in
``coach_sessions``, never sent to Tempo). At the end of each pass, the running activities that
Home Assistant's Garmin Connect integration has read from Garmin are linked to the sessions of
the same day.

The day is the only key: the integration (3.1.3, ha-garmin 0.2.2) keeps an activity's main
fields only, not the workout it followed. Its sensor « Last activities » lists the latest 10
activities, any sport, each with its start (UTC), duration and distance; the integration
refreshes it from Garmin at its own interval.

``Runs`` reads the sensor; ``link`` keeps, per session id, its run (``Run``) or None (its day
passed without one), in the state's ``runs``.
"""

import logging
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, tzinfo
from typing import TYPE_CHECKING

import httpx2
from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter

if TYPE_CHECKING:
    from coachbox.service import State

logger = logging.getLogger(__name__)

ENTITY = "sensor.garmin_connect_last_activities"
"""The integration's sensor « Last activities »: its attribute ``last_activities``."""
DAYS = 7
"""Sessions linked: those of the last 7 days, today included, by default
(``COACHBOX_GARMIN_RUNS_DAYS``)."""


class Run(BaseModel):
    """A run of Garmin, as the state keeps it and ``coach_sessions`` shows it."""

    id: int
    """Garmin's activity id."""
    start: datetime
    """In the local time zone (``COACHBOX_TIMEZONE``): its date is the day of the run."""
    minutes: int
    km: float | None


class _Activity(BaseModel):
    """An activity of the sensor: the fields read."""

    id: int = Field(alias="activityId")
    start: AwareDatetime = Field(alias="startTime")
    seconds: float = Field(alias="duration")
    meters: float | None = Field(None, alias="distance")


_ACTIVITIES = TypeAdapter(list[_Activity])


def _running(kind: object) -> bool:
    """Garmin's running types (``activityType``): running, trail_running, treadmill_running,
    track_running, virtual_run, ultra_run…; any other sport is left out."""
    return isinstance(kind, str) and "run" in kind


class Runs:
    """Reads the runs at the end of a pass and links them to the sessions, best effort."""

    def __init__(self, http: httpx2.Client, tz: tzinfo, days: int = DAYS) -> None:
        """``http``: a client with Home Assistant's base URL and token, as ``garmin.Sync``'s.
        ``tz``: the local time zone, that of a run's day. ``days``: the sessions linked, those
        of the last days, today included."""
        self._http = http
        self._tz = tz
        self._days = days
        self._failed: str | None = None
        """Why the last read failed, logged once."""

    def __call__(self, state: "State", today: date, save: Callable[[], None]) -> None:
        """Link the runs read to the sessions (``link``), saving if it changed something. Read
        failed (Home Assistant unavailable, no such sensor, an answer not understood): nothing
        changes, said once in the log, never in ``/health`` (shown only)."""
        try:
            found = self._read()
        except Exception as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            cause = f"HTTP {status}" if status else type(exc).__name__
            if cause != self._failed:
                logger.warning("Garmin: %s not read (%s): the runs wait", ENTITY, cause)
                self._failed = cause
            return
        self._failed = None
        if link(state, found, today, self._days):
            save()

    def _read(self) -> list[Run]:
        response = self._http.get(f"/api/states/{ENTITY}")
        response.raise_for_status()
        listed = response.json()["attributes"]["last_activities"]
        # Other sports are left out before validation: none of their fields matters.
        activities = _ACTIVITIES.validate_python(
            [a for a in listed if _running(a.get("activityType"))]
        )
        return [
            Run(
                id=a.id,
                start=a.start.astimezone(self._tz),
                minutes=round(a.seconds / 60),
                km=None if a.meters is None else round(a.meters / 1000, 2),
            )
            for a in activities
        ]


def day(state: "State", ref: str) -> date | None:
    """The day of the session ``ref`` in the Garmin calendar, the day its workout was offered
    on the watch (the day Tempo placed it on, ``garmin.day``), else its own day; None: no such
    session, or no day."""
    session = state.sessions.get(ref)
    if session is None:
        return None
    scheduled = state.garmin.get(ref)
    return scheduled.day if scheduled is not None and scheduled.day is not None else session.day


def link(state: "State", found: list[Run], today: date, days: int) -> bool:
    """Link each session of the last ``days`` (today included) to a run of its day not linked
    yet: the runs of a day, by start, to its sessions, by time (without a time: last). A
    session of a past day without a run gets None (not done); today's waits. A link stays,
    even once the run leaves the sensor's list, until the session goes or changes its day.
    Returns whether ``state.runs`` changed."""
    before = dict(state.runs)
    for ref, run in list(state.runs.items()):
        when = day(state, ref)
        if when is None or (when >= today if run is None else run.start.date() != when):
            del state.runs[ref]
    taken = {run.id for run in state.runs.values() if run is not None}
    free: dict[date, list[Run]] = {}
    for run in sorted(found, key=lambda run: run.start):
        if run.id not in taken:
            free.setdefault(run.start.date(), []).append(run)
    first = today - timedelta(days=days - 1)
    planned = [
        (when, state.sessions[ref].start_time or time.max, ref)
        for ref in state.sessions
        if (when := day(state, ref)) is not None and first <= when <= today
    ]
    for when, _, ref in sorted(planned):
        if state.runs.get(ref) is not None:
            continue
        if free.get(when):
            run = state.runs[ref] = free[when].pop(0)
            logger.info("Garmin: %s done (run %d)", ref, run.id)
        elif when < today:
            state.runs[ref] = None
    return state.runs != before
