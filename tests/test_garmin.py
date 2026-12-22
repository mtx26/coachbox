"""Garmin: a structured session as a Garmin workout (a mapping onto python-garminconnect's
typed models), the day it is scheduled on (where Tempo placed it, else its own), and a pass
bringing the Garmin calendar up to date through Home Assistant's Garmin Connect integration,
simulated (created, unchanged, changed, moved by Tempo, removed, past, already gone, Home
Assistant down, Garmin failing, integration needing its owner, no integration, Tempo unable
to say where it placed the sessions)."""

import logging
from datetime import date
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fake_ha import FakeHomeAssistant
from fake_tempo import BEFORE_42, FakeTempo, activity, utc

from coachbox import garmin, texts
from coachbox.garmin import Scheduled, Sync, workout
from coachbox.service import State
from coachbox.session import Session
from coachbox.tempo import Tempo, placements

TODAY = date(2026, 11, 20)  # a Friday
TZ = ZoneInfo("Europe/Brussels")
"""``COACHBOX_TIMEZONE``, Tempo's."""
SETUP = texts.GARMIN_SETUP()
"""The integration's problem."""
WAIT = 42.0
"""``COACHBOX_GARMIN_TIMEOUT``, in seconds."""


def session(title: str = "Fractionné", day: str | None = "2026-11-26", **fields: Any) -> Session:
    """A session (invented)."""
    return Session.model_validate(
        {
            "kind": "training",
            "title": title,
            "day": day,
            "week": None,
            "start_time": None,
            "duration_minutes": None,
            "blocks": [],
            "notes": "",
        }
        | fields
    )


def step(kind: str, **fields: Any) -> dict[str, Any]:
    return {
        "type": kind,
        "seconds": None,
        "meters": None,
        "pace": None,
        "heart_rate": None,
        "description": "",
    } | fields


# 15 min warm-up at 130-150 bpm, 6 x (1000 m at 3:45-3:55/km, 2 min recovery), 2000 m at
# 4:00-4:10/km and 160-170 bpm, cool-down until the lap button; 1 h 15 in all: invented.
INTERVALS = session(
    duration_minutes=75,
    blocks=[
        {"repeat": 1, "steps": [step("warmup", seconds=900, heart_rate={"low": 130, "high": 150})]},
        {
            "repeat": 6,
            "steps": [
                step("interval", meters=1000, pace={"fastest": 225, "slowest": 235}),
                step("recovery", seconds=120, description="trot"),
            ],
        },
        {
            "repeat": 1,
            "steps": [
                step(
                    "interval",
                    meters=2000,
                    pace={"fastest": 240, "slowest": 250},
                    heart_rate={"low": 160, "high": 170},
                ),
                step("cooldown", description="footing léger"),
            ],
        },
    ],
    notes="Sur piste.",
)

TIME = {"conditionTypeId": 2, "conditionTypeKey": "time", "displayOrder": 2, "displayable": True}
DISTANCE = {
    "conditionTypeId": 3,
    "conditionTypeKey": "distance",
    "displayOrder": 3,
    "displayable": True,
}
LAP = {
    "conditionTypeId": 1,
    "conditionTypeKey": "lap.button",
    "displayOrder": 1,
    "displayable": True,
}
NO_TARGET = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1}
PACE = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone", "displayOrder": 1}
HEART_RATE = {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone"}
RUNNING = {"sportTypeId": 1, "sportTypeKey": "running"}


def kind(key: str, number: int) -> dict[str, Any]:
    return {"stepTypeId": number, "stepTypeKey": key, "displayOrder": number}


def test_a_structured_session_maps_onto_a_garmin_running_workout() -> None:
    assert workout(INTERVALS).to_dict() == {
        "workoutName": "Fractionné",
        "sportType": RUNNING | {"displayOrder": 1},
        "estimatedDurationInSecs": 4500,
        "workoutSegments": [
            {
                "segmentOrder": 1,
                "sportType": RUNNING,
                "workoutSteps": [
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 1,
                        "stepType": kind("warmup", 1),
                        "endCondition": TIME,
                        "endConditionValue": 900.0,
                        "targetType": HEART_RATE | {"displayOrder": 1},
                        "targetValueOne": 130.0,
                        "targetValueTwo": 150.0,
                    },
                    {
                        "type": "RepeatGroupDTO",
                        "stepOrder": 2,
                        "stepType": kind("repeat", 6),
                        "numberOfIterations": 6,
                        "workoutSteps": [
                            {
                                "type": "ExecutableStepDTO",
                                "stepOrder": 3,
                                "stepType": kind("interval", 3),
                                "endCondition": DISTANCE,
                                "endConditionValue": 1000.0,
                                # A speed range in m/s: the slowest pace is the lower limit.
                                "targetType": PACE,
                                "targetValueOne": 1000 / 235,
                                "targetValueTwo": 1000 / 225,
                            },
                            {
                                "type": "ExecutableStepDTO",
                                "stepOrder": 4,
                                "stepType": kind("recovery", 4),
                                "endCondition": TIME,
                                "endConditionValue": 120.0,
                                "targetType": NO_TARGET,
                                "description": "trot",
                            },
                        ],
                        "endCondition": {
                            "conditionTypeId": 7,
                            "conditionTypeKey": "iterations",
                            "displayOrder": 7,
                            "displayable": False,
                        },
                        "endConditionValue": 6.0,
                        "smartRepeat": False,
                    },
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 5,
                        "stepType": kind("interval", 3),
                        "endCondition": DISTANCE,
                        "endConditionValue": 2000.0,
                        "targetType": PACE,
                        "targetValueOne": 1000 / 250,
                        "targetValueTwo": 1000 / 240,
                        # Both: the pace first, the heart rate as Garmin's second target.
                        "secondaryTargetType": HEART_RATE | {"displayOrder": 2},
                        "secondaryTargetValueOne": 160.0,
                        "secondaryTargetValueTwo": 170.0,
                    },
                    {
                        "type": "ExecutableStepDTO",
                        "stepOrder": 6,
                        "stepType": kind("cooldown", 2),
                        "endCondition": LAP,
                        "targetType": NO_TARGET,
                        "description": "footing léger",
                    },
                ],
            }
        ],
        "author": {},
        "description": "Sur piste.",
    }


def test_rest_and_other_steps_keep_their_garmin_type() -> None:
    blocks = [{"repeat": 1, "steps": [step("rest", seconds=90), step("other", meters=400)]}]
    steps = workout(session(blocks=blocks)).to_dict()["workoutSegments"][0]["workoutSteps"]
    assert [(s["stepType"], s["endCondition"]["conditionTypeKey"]) for s in steps] == [
        (kind("rest", 5), "time"),
        (kind("other", 7), "distance"),
    ]


def test_a_session_without_steps_is_one_step_its_stated_duration_else_the_lap_button() -> None:
    long = workout(session("Sortie longue", duration_minutes=90, notes="1h30 tranquille"))
    assert long.to_dict() | {"workoutSegments": None} == {
        "workoutName": "Sortie longue",
        "sportType": RUNNING | {"displayOrder": 1},
        "estimatedDurationInSecs": 5400,
        "workoutSegments": None,
        "author": {},
        "description": "1h30 tranquille",
    }
    other = kind("other", 7)
    assert long.to_dict()["workoutSegments"][0]["workoutSteps"] == [
        {
            "type": "ExecutableStepDTO",
            "stepOrder": 1,
            "stepType": other,
            "endCondition": TIME,
            "endConditionValue": 5400.0,
            "targetType": NO_TARGET,
        }
    ]
    race = workout(session("10 km", kind="race")).to_dict()
    assert "description" not in race and race["estimatedDurationInSecs"] == 0
    assert race["workoutSegments"][0]["workoutSteps"] == [
        {
            "type": "ExecutableStepDTO",
            "stepOrder": 1,
            "stepType": other,
            "endCondition": LAP,
            "targetType": NO_TARGET,
        }
    ]


def test_garmin_gets_the_day_tempo_placed_the_session_on_else_its_own_day() -> None:
    placed = date(2026, 11, 27)
    assert garmin.day(session(), placed) == placed
    assert garmin.day(session(), None) == date(2026, 11, 26)  # not placed: its suggested day
    assert garmin.day(session(day=None, week="2026-11-23"), placed) is None  # no day: not sent


def test_tempo_s_placements_are_the_local_days_of_its_sessions() -> None:
    """``list_activities`` (Tempo#42): the day, in Tempo's timezone, of an element's planned
    start, else of its first session in the plan (done or missed: no longer planned)."""
    answer = {
        "activities": [
            activity("s1", utc("2026-11-26T23:30")),  # 00:30 on the 27th in Brussels
            activity("s2", utc("2026-11-24T17:00"), state="done"),
            activity("s3", utc("2026-11-28T09:00"), scheduling="fixed"),  # its own start
            activity("s4") | {"planned_start": "2026-11-29T18:00"},  # no offset: Tempo's time
            activity("s5"),  # not placed: to confirm, without its duration
            activity("s6", utc("2026-11-25T17:00"), source="moodle"),  # not coachbox's
            {
                k: v
                for k, v in activity("s7", utc("2026-11-25T17:00")).items()
                if k != "external_id"
            },
        ]
    }
    assert placements(answer, TZ) == {
        "s1": date(2026, 11, 27),
        "s2": date(2026, 11, 24),
        "s3": date(2026, 11, 28),
        "s4": date(2026, 11, 29),
    }


class Pass:
    """Passes over one state with a simulated Home Assistant and its Garmin integration."""

    def __init__(self, tmp_path: Path) -> None:
        self.ha = FakeHomeAssistant()
        self.tempo = FakeTempo()
        self.sync = Sync(self.ha.client(), timeout=WAIT, tz=TZ)
        self.path = tmp_path / "state.json"
        self.state = State()

    def run(self, today: date = TODAY) -> list[tuple[Any, ...]]:
        """One pass; the calls Garmin received during it."""
        before = len(self.ha.calls)
        with self.tempo.client() as http:
            self.sync(
                self.state, today, lambda: self.state.save(self.path), Tempo(http, "flexible")
            )
        saved = State.load(self.path)  # saved as it goes
        assert (saved.garmin, saved.problems) == (self.state.garmin, self.state.problems)
        return self.ha.calls[before:]


@pytest.fixture
def passes(tmp_path: Path) -> Pass:
    passes = Pass(tmp_path)
    passes.state.save(passes.path)
    return passes


def test_a_session_becomes_a_workout_scheduled_on_its_day(passes: Pass) -> None:
    """No send to the watch: Garmin's calendar sync brings it there."""
    passes.state.sessions = {
        "s1": INTERVALS,
        "s2": session("Footing", day=None, week="2026-11-23"),  # no day yet (Tempo#42)
    }
    assert passes.run() == [("create", "Fractionné"), ("schedule", 101, "2026-11-26")]
    assert passes.ha.workouts == {101: workout(INTERVALS).to_dict()}  # the library's JSON
    assert passes.state.garmin == {
        "s1": Scheduled(
            workout_id=101,
            workout=workout(INTERVALS).to_dict(),
            schedule_id=102,
            day=date(2026, 11, 26),
        )
    }
    status = passes.sync.status
    assert status is not None and status.synced is not None and status.error is None
    assert passes.run() == []  # unchanged: no service called
    assert passes.ha.timeouts == {WAIT}  # each service call waits as long as set


def test_a_changed_session_updates_its_workout_in_place_and_moves_it(passes: Pass) -> None:
    passes.state.sessions = {"s1": INTERVALS}
    passes.run()
    passes.state.sessions["s1"] = INTERVALS.model_copy(update={"title": "Fractionné court"})
    assert passes.run() == [("update", 101, "Fractionné court")]  # same workout, same day
    passes.state.sessions["s1"] = INTERVALS.model_copy(update={"day": date(2026, 11, 27)})
    assert passes.run() == [
        ("update", 101, "Fractionné"),
        ("unschedule", 102),
        ("schedule", 101, "2026-11-27"),
    ]
    assert passes.state.garmin["s1"] == Scheduled(
        workout_id=101,
        workout=workout(INTERVALS).to_dict(),
        schedule_id=103,
        day=date(2026, 11, 27),
    )
    assert passes.ha.schedules == {103: 101}


def test_garmin_follows_the_day_tempo_placed_the_session_on(passes: Pass) -> None:
    """Read once a pass (Tempo#42): a session Tempo moves is moved in Garmin at the next pass;
    one Tempo has not placed yet is on its own day."""
    passes.state.sessions = {"s1": INTERVALS, "s2": session("Footing", "2026-11-24")}
    passes.tempo.activities = [activity("s1", utc("2026-11-27T17:00")), activity("s2")]
    assert passes.run() == [
        ("create", "Footing"),
        ("schedule", 101, "2026-11-24"),
        ("create", "Fractionné"),
        ("schedule", 103, "2026-11-27"),
    ]
    passes.tempo.activities = [
        activity("s1", utc("2026-11-25T17:00")),
        activity("s2", utc("2026-11-24T06:00")),
    ]
    assert passes.run() == [("unschedule", 104), ("schedule", 103, "2026-11-25")]
    assert passes.tempo.reads == 2
    status = passes.sync.status
    assert status is not None and status.error is None
    # Done the day before its own day: left where it was done.
    passes.tempo.activities[0] = activity("s1", utc("2026-11-25T17:00"), state="done")
    assert passes.run(today=date(2026, 11, 26)) == []


UNKNOWN = "Garmin: where Tempo placed the sessions is unknown"


@pytest.mark.parametrize(
    ("forbidden", "cause"),
    [
        (False, f"RefusedError: {BEFORE_42}"),  # today's Tempo: the source refused
        (True, "NotAllowedError: Tempo: HTTP 403"),  # the read refused to coachbox's token
    ],
)
def test_until_tempo_42_the_sessions_are_on_their_own_day(
    passes: Pass, caplog: pytest.LogCaptureFixture, forbidden: bool, cause: str
) -> None:
    """Tempo refusing the read (before Tempo#42): said once in the log, never in ``/health``
    nor notified (expected until Tempo#42 is published)."""
    passes.state.sessions = {"s1": INTERVALS}
    passes.tempo.forbidden = forbidden
    with caplog.at_level(logging.INFO):
        assert passes.run() == [("create", "Fractionné"), ("schedule", 101, "2026-11-26")]
        assert passes.run() == []
    assert [r.getMessage() for r in caplog.records if "Tempo" in r.getMessage()] == [
        f"{UNKNOWN} ({cause}): each on its own day"
    ]
    status = passes.sync.status
    assert status is not None and status.error is None and passes.state.problems == {}
    passes.tempo.forbidden = False
    passes.tempo.activities = [activity("s1", utc("2026-11-27T17:00"))]  # Tempo#42 published
    assert passes.run() == [("unschedule", 102), ("schedule", 101, "2026-11-27")]


@pytest.mark.parametrize(
    ("broken", "cause"),
    [
        ({"down": True}, "TempoUnavailableError: Tempo: HTTP 503"),
        (
            {"activities": [activity("s1") | {"planned_start": "vendredi"}]},
            "ValueError: Invalid isoformat string: 'vendredi'",
        ),
    ],
)
def test_tempo_unreachable_or_unreadable_leaves_the_garmin_days_as_they_are(
    passes: Pass, caplog: pytest.LogCaptureFixture, broken: dict[str, Any], cause: str
) -> None:
    """Never back to the coach's day and forth again: a session already in the Garmin calendar
    keeps its day there, one never scheduled goes on its own day."""
    passes.state.sessions = {"s1": INTERVALS}
    passes.tempo.activities = [activity("s1", utc("2026-11-27T17:00"))]
    passes.run()  # on Tempo's day, the 27th
    for name, value in broken.items():
        setattr(passes.tempo, name, value)
    passes.state.sessions["s2"] = session("Footing", "2026-11-24")
    with caplog.at_level(logging.INFO):
        assert passes.run() == [("create", "Footing"), ("schedule", 103, "2026-11-24")]
        assert passes.run() == []
    assert [r.getMessage() for r in caplog.records if "Tempo" in r.getMessage()] == [
        f"{UNKNOWN} ({cause}): Garmin keeps the days it has"
    ]
    status = passes.sync.status
    assert status is not None and status.error is None and passes.state.problems == {}
    assert passes.state.garmin["s1"].day == date(2026, 11, 27)


def test_a_removed_session_has_its_workout_deleted_with_its_calendar_entry(passes: Pass) -> None:
    passes.state.sessions = {"s1": INTERVALS, "s2": session("Footing", "2026-11-24")}
    passes.run()
    del passes.state.sessions["s1"]
    passes.state.sessions["s2"] = session("Footing", day=None, week="2026-11-23")  # no day
    # By the order they were sent in: the Footing first (its day was earlier).
    assert passes.run() == [("delete", 101), ("delete", 103)]
    assert passes.state.garmin == {} and passes.ha.workouts == {} and passes.ha.schedules == {}


def test_a_past_session_is_not_sent_nor_changed(passes: Pass) -> None:
    passes.state.sessions = {"s0": session("Footing", "2026-11-19"), "s1": INTERVALS}
    assert passes.run() == [("create", "Fractionné"), ("schedule", 101, "2026-11-26")]
    passes.state.sessions["s1"] = INTERVALS.model_copy(update={"notes": "Sur route."})
    assert passes.run(today=date(2026, 11, 27)) == []  # its day is past: left as it was
    assert passes.run(today=date(2026, 11, 26)) == [("update", 101, "Fractionné")]


def test_home_assistant_down_is_said_then_everything_waits_for_the_next_pass(
    passes: Pass,
) -> None:
    passes.state.sessions = {"s1": INTERVALS}
    passes.ha.down = True
    assert passes.run() == []
    status = passes.sync.status
    assert status is not None and status.synced is None and status.error_at is not None
    assert status.error == (
        "Appel à Home Assistant impossible (ConnectError) : nouvel essai à la prochaine passe."
    )
    assert passes.state.garmin == {} and passes.state.problems == {}  # not notified
    passes.ha.down = False
    assert passes.run() == [("create", "Fractionné"), ("schedule", 101, "2026-11-26")]
    assert status.synced is not None and status.synced > status.error_at  # the error is past


def test_a_failure_half_way_is_never_a_duplicate(
    passes: Pass, caplog: pytest.LogCaptureFixture
) -> None:
    passes.state.sessions = {"s1": INTERVALS, "s2": session("Footing", "2026-11-27")}
    passes.ha.failing = {"schedule_workout"}
    with caplog.at_level(logging.WARNING):
        assert passes.run() == [("create", "Fractionné"), ("create", "Footing")]
    status = passes.sync.status
    assert status is not None and status.error == (
        "Envoi d'une séance à Garmin impossible (HTTP 500) : nouvel essai à la prochaine "
        "passe ; la séance est dans le journal."
    )
    assert "Failed to schedule workout: POST failed: 503" in caplog.text  # the log has it
    assert passes.state.garmin["s1"].schedule_id is None  # the workout is kept, not created again
    assert passes.state.problems == {}  # Garmin may be back at the next pass: not notified
    passes.ha.failing = set()
    assert passes.run() == [("schedule", 101, "2026-11-26"), ("schedule", 102, "2026-11-27")]


def test_a_failed_removal_is_said_and_tried_again(passes: Pass) -> None:
    passes.state.sessions = {"s1": INTERVALS}
    passes.run()
    del passes.state.sessions["s1"]
    passes.ha.failing = {"delete_workout"}
    assert passes.run() == []
    status = passes.sync.status
    assert status is not None and status.error == (
        "Retrait d'une séance de Garmin impossible (HTTP 500) : nouvel essai à la prochaine "
        "passe ; la séance est dans le journal."
    )
    assert "s1" in passes.state.garmin  # kept until Garmin removes it
    passes.ha.failing = set()
    assert passes.run() == [("delete", 101)]
    assert passes.state.garmin == {}


def test_what_is_already_gone_from_garmin_is_done(passes: Pass) -> None:
    """The owner deleted the calendar entry, then the workout, in Garmin Connect: Garmin's 404,
    which the integration reports in its message, counts as done."""
    passes.state.sessions = {"s1": INTERVALS}
    passes.run()
    passes.ha.schedules.clear()
    passes.state.sessions["s1"] = INTERVALS.model_copy(update={"day": date(2026, 11, 27)})
    assert passes.run() == [("schedule", 101, "2026-11-27")]
    passes.ha.workouts.clear()
    del passes.state.sessions["s1"]
    assert passes.run() == []
    assert passes.state.garmin == {}
    status = passes.sync.status
    assert status is not None and status.error is None


@pytest.mark.parametrize(
    "broken",
    [
        {"invalid": "Garmin Connect integration is not loaded"},  # e.g. its login failed
        {"invalid": "Garmin Connect integration is not configured"},  # its account removed
        {"relogin": True},  # Garmin refuses the integration's tokens
    ],
)
def test_an_integration_that_needs_its_owner_is_a_problem_until_it_works(
    passes: Pass, broken: dict[str, Any]
) -> None:
    passes.state.sessions = {"s0": session("Côtes", "2026-11-24")}
    passes.run()
    del passes.state.sessions["s0"]
    for name, value in broken.items():
        setattr(passes.ha, name, value)
    assert passes.run() == []  # a removal alone meets it too
    assert passes.state.problems == {"garmin": SETUP}
    status = passes.sync.status
    assert status is not None and status.error == SETUP
    passes.state.sessions = {"s1": INTERVALS, "s2": session("Footing", "2026-11-27")}
    assert passes.run() == [] and passes.state.problems == {"garmin": SETUP}
    passes.ha.invalid, passes.ha.relogin = None, False  # the owner repaired it in HA
    assert passes.run() == [
        ("delete", 101),
        ("create", "Fractionné"),
        ("schedule", 103, "2026-11-26"),
        ("create", "Footing"),
        ("schedule", 105, "2026-11-27"),
    ]
    assert passes.state.problems == {}


def test_a_plain_refusal_fails_the_session_and_is_not_a_problem(
    passes: Pass, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Home Assistant's 400 without a reason: no such service (the integration unloaded since
    the check) or data its schema refused. Not the owner's to fix: never notified."""
    passes.state.sessions = {"s1": INTERVALS}
    passes.ha.loaded = False
    monkeypatch.setattr(Sync, "_loaded", lambda self: True)  # unloaded right after the check
    assert passes.run() == []
    status = passes.sync.status
    assert status is not None and status.error is not None and "(HTTP 400)" in status.error
    assert passes.state.problems == {} and passes.state.garmin == {}


def test_without_the_integration_nothing_is_sent_and_it_is_said_once(
    passes: Pass, caplog: pytest.LogCaptureFixture
) -> None:
    passes.state.sessions = {"s1": INTERVALS}
    passes.state.problems = {"garmin": SETUP}  # met before the owner removed the integration
    passes.ha.loaded = False
    with caplog.at_level(logging.INFO):
        assert passes.run() == []
        assert passes.run() == []
    assert passes.sync.status is None and passes.state.problems == {}
    assert passes.tempo.reads == 0  # nothing to place
    assert [r.getMessage() for r in caplog.records if r.name == "coachbox.garmin"] == [
        "Garmin: Home Assistant has no garmin_connect integration loaded: nothing sent"
    ]
    passes.ha.loaded = True  # the owner added their account
    assert passes.run() == [("create", "Fractionné"), ("schedule", 101, "2026-11-26")]
