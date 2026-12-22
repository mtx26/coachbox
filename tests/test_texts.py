"""The texts coachbox emits: each one in both languages, the durations, and the distances and
paces in the unit set."""

from string import Formatter

import pytest

from coachbox import texts
from coachbox.texts import Text, distance, from_km, more_than, pace


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (3600, "plus d'une heure"),  # /health with passes every 30 minutes
        (7200, "plus de 2 heures"),
        (300, "plus de 5 minutes"),  # an e-mail read by Claude for too long
        (60, "plus d'une minute"),
        (5400, "plus de 90 minutes"),
        (90, "plus de 90 secondes"),
        (1, "plus d'une seconde"),
        (0.5, "plus de 0.5 secondes"),
    ],
)
def test_a_duration_in_the_largest_unit_that_divides_it(seconds: float, words: str) -> None:
    assert more_than(seconds) == words


@pytest.mark.usefixtures("english_miles")
@pytest.mark.parametrize(
    ("seconds", "words"),
    [(3600, "more than one hour"), (300, "more than 5 minutes"), (0.5, "more than 0.5 seconds")],
)
def test_a_duration_in_english(seconds: float, words: str) -> None:
    assert more_than(seconds) == words


def _fields(text: str) -> set[str]:
    return {name for _, name, _, _ in Formatter().parse(text) if name is not None}


def test_each_text_has_both_languages_with_the_same_fields() -> None:
    catalogue = [value for value in vars(texts).values() if isinstance(value, Text)]
    catalogue += list(texts.STEPS.values())
    assert len(catalogue) > 40
    for text in catalogue:
        assert text.fr and text.en, text
        assert _fields(text.fr) == _fields(text.en), text


@pytest.mark.parametrize(
    ("meters", "km", "mi"),
    [
        (400, "400 m", "400 m"),
        (1000, "1000 m", "1000 m"),  # a 1000 m repetition, not « 1 km »
        (1500, "1500 m", "1500 m"),
        (1600, "1600 m", "1600 m"),  # 0.99 mi: track distances stay in meters
        (1609, "1609 m", "1 mi"),  # a mile, as Claude gives it in meters
        (2000, "2 km", "1.24 mi"),
        (5000, "5 km", "3.11 mi"),
    ],
)
def test_a_distance_in_the_unit(
    monkeypatch: pytest.MonkeyPatch, meters: int, km: str, mi: str
) -> None:
    assert distance(meters) == km
    monkeypatch.setattr(texts, "UNIT", "mi")
    assert distance(meters) == mi


def test_a_pace_and_a_run_in_the_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    assert (pace(270), pace(225), from_km(10.0)) == ("4:30", "3:45", 10.0)
    monkeypatch.setattr(texts, "UNIT", "mi")
    assert (pace(270), pace(225), from_km(10.0)) == ("7:15", "6:02", 6.21)


def test_the_language_and_the_unit_are_set_at_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(texts, "LANGUAGE", texts.LANGUAGE)  # restored after the test
    monkeypatch.setattr(texts, "UNIT", texts.UNIT)
    texts.use("en", "mi")
    assert (texts.PAST(), texts.UNIT) == (
        "This session's day is past: it would never reach the planner.",
        "mi",
    )
