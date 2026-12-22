"""The structured session: its checks, its duration from its steps, its readable text and the
element Tempo receives (fixed at its time, else flexible with its suggested day)."""

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from coachbox import coach
from coachbox.session import Session, minutes, text

# 15 min warm-up, 6 x (1000 m at 3:45-3:55/km, 2 min recovery), 10 min cool-down: invented.
INTERVALS: dict[str, Any] = {
    "kind": "training",
    "title": "Fractionné",
    "day": "2026-11-26",
    "week": None,
    "start_time": None,
    "duration_minutes": None,
    "blocks": [
        {
            "repeat": 1,
            "steps": [
                {
                    "type": "warmup",
                    "seconds": 900,
                    "meters": None,
                    "pace": None,
                    "heart_rate": None,
                    "description": "",
                }
            ],
        },
        {
            "repeat": 6,
            "steps": [
                {
                    "type": "interval",
                    "seconds": None,
                    "meters": 1000,
                    "pace": {"fastest": 225, "slowest": 235},
                    "heart_rate": None,
                    "description": "",
                },
                {
                    "type": "recovery",
                    "seconds": 120,
                    "meters": None,
                    "pace": None,
                    "heart_rate": None,
                    "description": "trot",
                },
            ],
        },
        {
            "repeat": 1,
            "steps": [
                {
                    "type": "cooldown",
                    "seconds": 600,
                    "meters": None,
                    "pace": None,
                    "heart_rate": {"low": 130, "high": 145},
                    "description": "",
                }
            ],
        },
    ],
    "notes": "Sur piste.",
}


def session(**fields: Any) -> Session:
    return Session.model_validate(INTERVALS | fields)


def step(**fields: Any) -> dict[str, Any]:
    plain = {"type": "interval", "seconds": 60, "meters": None, "pace": None}
    return plain | {"heart_rate": None, "description": ""} | fields


def test_the_duration_is_the_given_one_else_the_sum_of_the_steps() -> None:
    # 900 + 6 x (1000 m at the slowest 3:55/km = 235 s, + 120 s) + 600 = 3630 s: 61 min.
    assert minutes(session()) == 61
    assert minutes(session(duration_minutes=75)) == 75
    assert minutes(session(blocks=[])) is None  # no steps: unknown
    without_pace = [{"repeat": 1, "steps": [step(seconds=None, meters=1000)]}]
    assert minutes(session(blocks=without_pace)) is None
    lap = [{"repeat": 1, "steps": [step(seconds=None)]}]  # until the lap button
    assert minutes(session(blocks=lap)) is None


def test_the_steps_are_written_for_the_planning() -> None:
    assert text(session()) == (
        "Échauffement 15 min\n"
        "6 x (Effort 1000 m à 3:45-3:55/km ; Récupération 2 min (trot))\n"
        "Retour au calme 10 min à 130-145 bpm\n"
        "\n"
        "Sur piste."
    )
    assert text(session(blocks=[])) == "Sur piste."  # a session read from an e-mail
    blocks = [
        {
            "repeat": 1,
            "steps": [
                step(seconds=4500, pace={"fastest": 330, "slowest": 330}),
                step(type="rest", seconds=90),
                step(type="other", seconds=None, meters=5000, heart_rate={"low": 150, "high": 150}),
                step(type="cooldown", seconds=None),
            ],
        }
    ]
    assert text(session(blocks=blocks, notes="")) == (
        "Effort 1 h 15 min à 5:30/km\n"
        "Repos 1 min 30 s\n"
        "Autre 5 km à 150 bpm\n"
        "Retour au calme jusqu'au bouton Lap"
    )


@pytest.mark.usefixtures("english_miles")
def test_the_steps_are_written_in_the_language_and_unit_set() -> None:
    """Saved in meters and seconds per km, written in miles: 3:45/km is 6:02/mi."""
    assert text(session()) == (
        "Warm-up 15 min\n"
        "6 x (Interval 1000 m at 6:02-6:18/mi; Recovery 2 min (trot))\n"
        "Cool-down 10 min at 130-145 bpm\n"
        "\n"
        "Sur piste."
    )
    steps = [
        step(seconds=4500, pace={"fastest": 330, "slowest": 330}),
        step(type="rest", seconds=None, meters=5000, heart_rate={"low": 150, "high": 150}),
        step(type="cooldown", seconds=None),
    ]
    assert text(session(blocks=[{"repeat": 1, "steps": steps}], notes="")) == (
        "Interval 1 h 15 min at 8:51/mi\nRest 3.11 mi at 150 bpm\nCool-down until the lap button"
    )


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"day": None}, "its day"),  # nor week
        ({"day": None, "week": "2026-11-23", "kind": "race"}, "its day"),
        ({"duration_minutes": 0}, "positive"),
        ({"blocks": [{"repeat": 0, "steps": [step()]}]}, "positive"),
        ({"blocks": [{"repeat": 1, "steps": []}]}, "at least one step"),
        ({"blocks": [{"repeat": 1, "steps": [step(seconds=60, meters=200)]}]}, "or a distance"),
        ({"blocks": [{"repeat": 1, "steps": [step(seconds=0)]}]}, "positive"),
        (
            {"blocks": [{"repeat": 1, "steps": [step(pace={"fastest": 240, "slowest": 230})]}]},
            "fastest",
        ),
        (
            {"blocks": [{"repeat": 1, "steps": [step(heart_rate={"low": 160, "high": 150})]}]},
            "low",
        ),
        ({"blocks": [{"repeat": 1, "steps": [step(type="repeat")]}]}, "type"),
        ({"replaces": None}, "Extra inputs"),
    ],
)
def test_a_session_is_checked(fields: dict[str, Any], error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        session(**fields)


def body(**fields: Any) -> dict[str, Any]:
    """The element of ``INTERVALS`` with ``fields``."""
    return {
        "source": "coach",
        "external_id": "s1",
        "kind": "training",
        "title": "Fractionné",
        "notes": text(session()),
    } | fields


WEEK = {"window_start": "2026-11-23T00:00", "window_end": "2026-11-30T00:00"}


def test_with_its_day_and_time_a_training_is_fixed_for_its_duration() -> None:
    timed = session(start_time="18:30")
    assert coach.element("s1", timed, date(2026, 11, 26), ["s0"], "flexible") == body(
        scheduling="fixed", start="2026-11-26T18:30", duration_minutes=61
    )
    given = session(start_time="18:30", duration_minutes=75)
    assert coach.element("s1", given, date(2026, 11, 26), [], "flexible")["duration_minutes"] == 75


def test_without_its_time_a_training_is_flexible_with_its_suggested_day() -> None:
    assert coach.element("s1", session(), date(2026, 11, 26), ["s0"], "flexible") == body(
        scheduling="flexible",
        duration_minutes=61,
        **WEEK,
        after=["s0"],
        suggested_day="2026-11-26",
    )


def test_a_time_without_any_duration_stays_a_suggested_time() -> None:
    # Tempo refuses a fixed training without its duration: flexible, to confirm.
    unknown = session(start_time="18:30", blocks=[], notes="")
    assert coach.element("s1", unknown, date(2026, 11, 26), [], "flexible") == {
        "source": "coach",
        "external_id": "s1",
        "kind": "training",
        "title": "Fractionné",
        "notes": "",
        "scheduling": "flexible",
        **WEEK,
        "after": [],
        "suggested_day": "2026-11-26",
        "suggested_time": "18:30",
    }
