"""The runs done: the running activities that Home Assistant's Garmin Connect integration
(simulated) lists, linked to the sessions of their day and shown by ``coach_sessions``. A run of
the day, the day of the Garmin calendar, no run, another sport, a local day around midnight,
several sessions a day, the window, a late run, a link that stays or goes, Home Assistant
unavailable, and the pass that links them."""

import logging
from datetime import date, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fake_claude import FakeClaude
from fake_ha import FakeHomeAssistant
from mcp.server.mcpserver import MCPServer

from coachbox.claude import Claude
from coachbox.garmin import Scheduled
from coachbox.mail import Mail
from coachbox.runs import Runs
from coachbox.server import sessions
from coachbox.service import State, run_once
from coachbox.session import Session
from coachbox.tempo import Tempo

TZ = ZoneInfo("Europe/Brussels")
TODAY = date(2026, 11, 20)  # a Friday
MONDAY = date(2026, 11, 16)


def session(title: str, day: date, start_time: time | None = None) -> Session:
    """A session (invented)."""
    return Session(
        kind="training",
        title=title,
        day=day,
        week=None,
        start_time=start_time,
        duration_minutes=50,
        blocks=[],
        notes="",
    )


def activity(
    id_: int, start: str, kind: str = "running", seconds: float = 3000.4, meters: float = 10_004.2
) -> dict[str, Any]:
    """An activity as the sensor lists it (ha-garmin 0.2.2: its start in UTC, a few other
    fields); invented."""
    return {
        "activityId": id_,
        "activityName": "Invented",
        "activityType": kind,
        "startTime": start,
        "duration": seconds,
        "distance": meters,
        "averageHR": 150.0,
        "locationName": "Nowhere",
    }


class Box:
    """One state, linked by passes to the runs of a simulated Home Assistant."""

    def __init__(self, tmp_path: Path) -> None:
        self.ha = FakeHomeAssistant()
        self.runs = Runs(self.ha.client(), TZ, days=7)
        self.path = tmp_path / "state.json"
        self.state = State()

    def link(self, today: date = TODAY) -> dict[str, tuple[bool | None, dict[str, Any] | None]]:
        """One pass's linking; what ``coach_sessions`` then says: ``done`` and ``run`` by id."""
        self.runs(self.state, today, lambda: self.state.save(self.path))
        assert State.load(self.path).runs == self.state.runs  # saved
        return {s["id"]: (s["done"], s["run"]) for s in sessions(self.state)}


@pytest.fixture
def box(tmp_path: Path) -> Box:
    box = Box(tmp_path)
    box.state.save(box.path)
    return box


def test_a_run_is_linked_to_the_session_of_its_day(box: Box) -> None:
    box.state.sessions = {
        "mon": session("Footing", MONDAY),
        "now": session("Fractionné", TODAY),
        "next": session("Sortie longue", date(2026, 11, 22)),
    }
    box.ha.activities = [activity(1, "2026-11-16T17:30:00+00:00")]  # 18:30 in Brussels
    run = {"id": 1, "start": "2026-11-16T18:30:00+01:00", "minutes": 50, "km": 10.0}
    assert box.link() == {
        "mon": (True, run),
        "now": (None, None),  # not run yet: not known
        "next": (None, None),
    }
    box.ha.activities.append(activity(2, "2026-11-20T06:00:00+00:00", seconds=1830.0))
    assert box.link()["now"] == (
        True,
        {"id": 2, "start": "2026-11-20T07:00:00+01:00", "minutes": 30, "km": 10.0},
    )


@pytest.mark.usefixtures("english_miles")
def test_a_run_s_distance_is_shown_in_the_unit_set(box: Box) -> None:
    """Kept in km, shown in miles under the key ``mi``."""
    box.state.sessions = {"mon": session("Footing", MONDAY)}
    box.ha.activities = [activity(1, "2026-11-16T17:30:00+00:00")]
    assert box.link()["mon"] == (
        True,
        {"id": 1, "start": "2026-11-16T18:30:00+01:00", "minutes": 50, "mi": 6.21},
    )
    assert box.state.runs["mon"] is not None and box.state.runs["mon"].km == 10.0


def test_the_day_is_that_of_the_garmin_calendar(box: Box) -> None:
    """The integration keeps no link from an activity to its workout: the day the workout was
    on the watch, in the Garmin calendar, is the key."""
    box.state.sessions = {"wed": session("Fractionné", date(2026, 11, 18))}
    box.state.garmin = {
        "wed": Scheduled(workout_id=101, workout={}, schedule_id=102, day=date(2026, 11, 19))
    }
    box.ha.activities = [
        activity(1, "2026-11-18T17:00:00+00:00"),
        activity(2, "2026-11-19T17:00:00+00:00"),
    ]
    assert box.link()["wed"][1] == {
        "id": 2,
        "start": "2026-11-19T18:00:00+01:00",
        "minutes": 50,
        "km": 10.0,
    }


def test_without_a_run_a_past_session_was_not_done(box: Box) -> None:
    box.state.sessions = {"mon": session("Footing", MONDAY), "now": session("Côtes", TODAY)}
    assert box.link() == {"mon": (False, None), "now": (None, None)}


def test_another_sport_is_left_out(box: Box) -> None:
    box.state.sessions = {"mon": session("Footing", MONDAY)}
    box.ha.activities = [
        activity(1, "2026-11-16T17:30:00+00:00", kind="cycling", meters=30_000.0),
        activity(2, "2026-11-16T18:30:00+00:00", kind="strength_training"),
    ]
    assert box.link() == {"mon": (False, None)}
    box.ha.activities.append(activity(3, "2026-11-16T07:00:00+00:00", kind="trail_running"))
    assert box.link()["mon"][0] is True


def test_a_run_s_day_is_the_local_one(box: Box) -> None:
    box.state.sessions = {
        "mon": session("Footing", MONDAY),
        "tue": session("Côtes", date(2026, 11, 17)),
    }
    box.ha.activities = [activity(1, "2026-11-16T23:30:00+00:00")]  # 00:30 on Tuesday
    linked = box.link()
    assert linked["mon"] == (False, None)
    assert linked["tue"][0] is True


def test_the_runs_of_a_day_go_to_its_sessions_in_their_order(box: Box) -> None:
    box.state.sessions = {
        "a": session("Soir", MONDAY, time(18, 0)),
        "b": session("Matin", MONDAY, time(7, 0)),
        "c": session("Sans heure", MONDAY),
    }
    box.ha.activities = [  # newest first, as Garmin lists them
        activity(2, "2026-11-16T17:05:00+00:00"),
        activity(1, "2026-11-16T06:10:00+00:00"),
    ]
    linked = box.link()
    assert (linked["b"][1] or {})["id"] == 1
    assert (linked["a"][1] or {})["id"] == 2
    assert linked["c"] == (False, None)  # more sessions than runs


def test_only_the_sessions_of_the_window_are_linked(box: Box) -> None:
    """``COACHBOX_GARMIN_RUNS_DAYS`` 7: today and the 6 days before."""
    box.state.sessions = {
        "in": session("Footing", date(2026, 11, 14)),
        "out": session("Footing", date(2026, 11, 13)),
        "empty": session("Footing", date(2026, 11, 15)),
    }
    box.ha.activities = [
        activity(1, "2026-11-13T17:00:00+00:00"),
        activity(2, "2026-11-14T17:00:00+00:00"),
    ]
    linked = box.link()
    assert linked["in"][0] is True
    assert linked["out"] == (None, None)  # never looked at: not known
    assert linked["empty"] == (False, None)


def test_a_run_synced_late_is_linked_once_it_comes(box: Box) -> None:
    box.state.sessions = {"mon": session("Footing", MONDAY)}
    assert box.link() == {"mon": (False, None)}
    box.ha.activities = [activity(1, "2026-11-16T17:30:00+00:00")]  # the watch synced
    assert box.link()["mon"][0] is True


def test_a_link_stays_until_the_session_goes_or_moves(box: Box) -> None:
    box.state.sessions = {
        "mon": session("Footing", MONDAY),
        "tue": session("Côtes", date(2026, 11, 17)),
    }
    box.ha.activities = [activity(1, "2026-11-16T17:30:00+00:00")]
    box.link()
    box.ha.activities = [activity(9, "2026-11-19T10:00:00+00:00", kind="cycling")]
    assert box.link()["mon"][0] is True  # gone from the latest activities: still done
    box.state.sessions["mon"] = session("Footing", date(2026, 11, 23))  # moved on
    box.state.sessions["tue"] = session("Côtes", TODAY)  # not done on its new day yet
    assert box.link() == {"mon": (None, None), "tue": (None, None)}
    del box.state.sessions["mon"]
    box.link()
    assert box.state.runs == {}


def test_home_assistant_unavailable_changes_nothing_and_is_logged_once(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    box.state.sessions = {"mon": session("Footing", MONDAY)}
    box.ha.activities = [activity(1, "2026-11-16T17:30:00+00:00")]
    before = box.link()
    box.state.sessions["wed"] = session("Côtes", date(2026, 11, 18))
    cases: list[tuple[str, dict[str, Any]]] = [
        ("ConnectError", {"down": True}),
        ("HTTP 404", {"loaded": False}),  # the integration not loaded: no sensor
        ("ValidationError", {"activities": [{"activityType": "running"}]}),
    ]
    for cause, unavailable in cases:
        box.ha.down, box.ha.loaded = False, True
        for name, value in unavailable.items():
            setattr(box.ha, name, value)
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert box.link() == before | {"wed": (None, None)}  # not known, kept
            box.link()
        assert caplog.messages == [
            f"Garmin: sensor.garmin_connect_last_activities not read ({cause}): the runs wait"
        ]
    box.ha.down, box.ha.loaded, box.ha.activities = False, True, []
    assert box.link() == before | {"wed": (False, None)}


def test_a_pass_links_the_runs_at_its_end(box: Box) -> None:
    box.state.sessions = {"mon": session("Footing", MONDAY)}
    box.state.save(box.path)
    box.ha.activities = [activity(1, "2026-11-16T17:30:00+00:00")]

    class Mailbox:
        def fetch(self, since: date, today: date) -> list[Mail]:
            return []

    def tools(week: date, mail_id: str) -> MCPServer:
        raise AssertionError("no e-mail")

    def planning(request: httpx2.Request) -> httpx2.Response:
        raise AssertionError("a past session is not sent")

    claude = Claude(FakeClaude().client, "claude-sonnet-5-5")
    with httpx2.Client(base_url="http://tempo", transport=httpx2.MockTransport(planning)) as http:
        tempo = Tempo(http, "flexible")
        assert run_once(Mailbox(), claude, tools, tempo, box.path, TODAY, runs=box.runs) is None
    linked = State.load(box.path).runs["mon"]
    assert linked is not None and linked.id == 1
