"""A pass with a simulated Claude (it reads each e-mail and calls coachbox's own MCP tools) and
a simulated Tempo API: what Tempo receives and what the user is told; a session saved or
deleted in conversation; what an e-mail may change; the state of coachbox 0.5.0 and 0.6.0."""

import json
import logging
import re
import shutil
import subprocess
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fake_claude import FakeClaude, call, calls, error, message, report, saving
from fake_ha import FakeHomeAssistant
from fake_tempo import FakeTempo
from mcp.server.mcpserver import MCPServer

from coachbox import coach, notify, texts
from coachbox.claude import Claude
from coachbox.coach import CoachDays
from coachbox.garmin import Sync
from coachbox.mail import Mail
from coachbox.notify import Notifier
from coachbox.server import build
from coachbox.service import (
    LOOKBACK,
    ChangeError,
    Outcome,
    Sent,
    State,
    delete,
    deliver,
    past,
    run_once,
    save,
)
from coachbox.session import Session
from coachbox.tempo import Tempo

TODAY = date(2026, 11, 20)  # a Friday
WEEK = {"window_start": "2026-11-23T00:00", "window_end": "2026-11-30T00:00"}
ON_24 = {"window_start": "2026-11-24T00:00", "window_end": "2026-11-25T00:00"}
"""The window of a training on its day, Tuesday 24/11 (``COACHBOX_COACH_DAYS=fixed``)."""


def session(title: str, day: str | None, **fields: Any) -> dict[str, Any]:
    """A session as the tools take it (invented)."""
    return {
        "kind": "training",
        "title": title,
        "day": day,
        "week": None,
        "start_time": None,
        "duration_minutes": None,
        "blocks": [],
        "notes": "",
    } | fields


class Phones:
    """The phones, through Home Assistant: the problems notified (``notified``, with their tag
    and URL in ``sent``) and the tags cleared (``cleared``); ``down``: Home Assistant
    unreachable."""

    def __init__(self) -> None:
        self.notified: list[str] = []
        self.sent: list[tuple[str, str | None]] = []
        self.cleared: list[str] = []
        self.down = False

    def __call__(self, message: str, tag: str, url: str | None) -> None:
        if self.down:
            raise httpx2.ConnectError("down")
        self.notified.append(message)
        self.sent.append((tag, url))

    def clear(self, tag: str) -> None:
        if self.down:
            raise httpx2.ConnectError("down")
        self.cleared.append(tag)


class Box:
    """One coachbox: its mailbox, Claude, Tempo, its state file and the phones notified."""

    def __init__(self, tmp_path: Path) -> None:
        self.mails: list[Mail] = []
        self.claude = FakeClaude()
        self.api = FakeTempo()
        self.path = tmp_path / "state.json"
        self.phones = Phones()
        self.failure: str | None = None
        self.ha = FakeHomeAssistant()
        self.garmin = Sync(self.ha.client(), timeout=180.0, tz=ZoneInfo("Europe/Brussels"))
        self.days: CoachDays = "flexible"
        """``COACHBOX_COACH_DAYS``."""

    def fetch(self, since: date, today: date) -> list[Mail]:
        assert (since, today) == (date(2026, 11, 6), TODAY)
        return self.mails

    def receive(
        self,
        id_: str,
        *answers: httpx2.Response | Exception,
        text: str = "",
        subject: str = "Plan",
        sent: date = TODAY,
    ) -> None:
        """An e-mail, and Claude's answers when it reads it."""
        self.mails.append(Mail(id_, sent, text, subject))
        self.claude.answers += answers

    def http(self) -> httpx2.Client:
        return self.api.client()

    def run(self) -> list[tuple[str, dict[str, Any]]]:
        """One pass; the calls Tempo received during it."""
        before = len(self.api.calls)
        with self.http() as http:
            tempo = Tempo(http, self.days)

            def tools(week: date, mail_id: str) -> MCPServer:
                # As in the process: the pass's own tools change at once (it holds the lock).
                return build(self.path, lambda work: work(tempo, TODAY), None, week, mail_id)

            claude = Claude(self.claude.client, "claude-sonnet-5-5")
            self.failure = run_once(
                self, claude, tools, tempo, self.path, TODAY, self.phones, self.garmin
            )
        return self.api.calls[before:]

    def say(self, edit: Callable[[Path, Tempo], Outcome]) -> Outcome:
        """A change made in conversation (Lia, claude.ai): its outcome."""
        with self.http() as http:
            return edit(self.path, Tempo(http, self.days))

    def tell(self, fields: dict[str, Any], ref: str | None = None) -> Outcome:
        """A session saved in conversation: its outcome."""
        told = Session.model_validate(fields)
        return self.say(lambda path, tempo: save(path, tempo, TODAY, told, ref))

    def ids(self) -> dict[str, str]:
        """The id of each session, by title."""
        return {s.title: ref for ref, s in State.load(self.path).sessions.items()}


@pytest.fixture
def box(tmp_path: Path) -> Box:
    return Box(tmp_path)


def element(ref: str, title: str, day: str | None, **fields: Any) -> dict[str, Any]:
    """A training of the week ``WEEK``, suggested on ``day`` (None: no suggested day)."""
    return (
        {
            "source": "coach",
            "external_id": ref,
            "kind": "training",
            "title": title,
            "notes": "",
            "scheduling": "flexible",
            **WEEK,
            "after": [],
        }
        | ({} if day is None else {"suggested_day": day})
        | fields
    )


def results(box: Box, request: int) -> list[dict[str, Any]]:
    """The tool results Claude received in the request ``request``."""
    return list(box.claude.asked[request]["messages"][-1]["content"])


def test_an_e_mail_is_read_once_and_its_sessions_reach_tempo_at_once(box: Box) -> None:
    box.receive(
        "m1@club.be",
        calls(call("coach_sessions")),
        calls(saving(session("Sortie", "2026-11-25", duration_minutes=90))),
        report(),
        text="Mercredi : Sortie 1h30",
    )
    sent = box.run()
    ref = box.ids()["Sortie"]
    assert sent == [("create_event", element(ref, "Sortie", "2026-11-25", duration_minutes=90))]
    first = box.claude.asked[0]
    assert first["system"] == coach.INSTRUCTION
    (prompt,) = first["messages"]
    assert prompt["content"].startswith("E-mail date: 2026-11-20 (Friday).")
    assert prompt["content"].endswith("E-mail:\nMercredi : Sortie 1h30")
    assert json.loads(results(box, 1)[0]["content"][0]["text"]) == {"sessions": []}
    assert box.run() == [] and len(box.claude.asked) == 3  # read once, sent once
    assert State.load(box.path).read == ["m1@club.be"] and box.failure is None


def test_a_weekly_plan_saved_in_the_order_of_the_week_keeps_that_order(box: Box) -> None:
    box.receive(
        "plan",
        calls(
            saving(session("Test VMA", "2026-11-25", notes="RAC : 10'")),
            saving(session("Endurance", "2026-11-27", duration_minutes=75, notes="1h15'")),
            saving(session("Sortie longue", "2026-11-29", duration_minutes=85)),
        ),
        report(),
    )
    sent = box.run()
    vma, endurance, long = (box.ids()[t] for t in ("Test VMA", "Endurance", "Sortie longue"))
    assert sent == [
        ("create_event", element(vma, "Test VMA", "2026-11-25", notes="RAC : 10'")),
        (
            "create_event",
            element(
                endurance,
                "Endurance",
                "2026-11-27",
                notes="1h15'",
                duration_minutes=75,
                after=[vma],
            ),
        ),
        (
            "create_event",
            element(
                long, "Sortie longue", "2026-11-29", duration_minutes=85, after=[vma, endurance]
            ),
        ),
    ]


def test_a_correction_replaces_by_its_id_and_a_cancellation_deletes(box: Box) -> None:
    box.receive(
        "m1",
        calls(
            saving(session("Footing", "2026-11-25", duration_minutes=45)),
            saving(session("Fractionné", "2026-11-27", duration_minutes=60)),
        ),
        report(),
    )
    box.run()
    footing, intervals = box.ids()["Footing"], box.ids()["Fractionné"]
    box.receive(
        "m2",
        calls(call("coach_sessions")),
        calls(saving(session("Footing", "2026-11-25", duration_minutes=60), footing)),
        report(),
        text="Correction : mercredi, 1h et pas 45'",
    )
    assert box.run() == [
        ("create_event", element(footing, "Footing", "2026-11-25", duration_minutes=60))
    ]
    known = json.loads(results(box, 3)[0]["content"][0]["text"])["sessions"]
    assert [s["id"] for s in known] == [footing, intervals]  # what Claude replaces by id
    box.receive("m3", calls(call("delete_session", id=intervals)), report())
    assert box.run() == [("delete_event", {"source": "coach", "external_id": intervals})]
    assert list(State.load(box.path).sessions) == [footing]  # never duplicated


def problems(box: Box) -> dict[str, str]:
    return State.load(box.path).problems


def test_a_session_without_a_clear_day_is_a_problem(box: Box) -> None:
    box.receive("m1", calls(saving(session("Footing", "2026-11-25"))), report("Côtes", "Cross"))
    box.run()
    expected = {
        f"m1#{n}": f"E-mail du coach du 20/11 « Plan » : la séance « {title} » n'a pas de jour "
        "clair ; elle n'est pas envoyée au planning."
        for n, title in ((1, "Côtes"), (2, "Cross"))
    }
    assert problems(box) == expected
    assert box.phones.notified == list(expected.values())


@pytest.mark.usefixtures("english_miles")
def test_the_problems_are_in_the_language_set(box: Box) -> None:
    box.receive("m1", calls(saving(session("Footing", "2026-11-25"))), report("Côtes"))
    box.run()
    assert problems(box) == {
        "m1#1": 'Coach\'s e-mail of 20 Nov "Plan": the session "Côtes" has no clear day; it is '
        "not sent to the planner."
    }
    box.api.refused["*"] = "locked"
    ref = box.tell(session("Footing", "2026-11-24")).id
    assert (
        problems(box)[ref]
        == 'Coach\'s session "Footing" (24 Nov): the planner refused it (locked).'
    )


def test_the_mailbox_window_and_the_instruction_are_settings(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    lookback = LOOKBACK / 2  # COACHBOX_LOOKBACK_DAYS=7
    searched: list[date] = []

    def fetch(since: date, today: date) -> list[Mail]:
        searched.append(since)
        return box.mails

    monkeypatch.setattr(box, "fetch", fetch)
    box.receive("m1", error(529, "overloaded_error"), subject="S48")
    with box.http() as http:
        tempo = Tempo(http, box.days)
        claude = Claude(box.claude.client, "claude-sonnet-5-5")
        run_once(
            box,
            claude,
            lambda *mail: build(box.path, lambda work: work(tempo, TODAY), None, *mail),
            tempo,
            box.path,
            TODAY,
            lookback=lookback,
            instruction="Read the e-mail.",
        )
    assert searched == [date(2026, 11, 13)]
    assert box.claude.asked[0]["system"] == "Read the e-mail."
    assert problems(box)["m1"].endswith(
        "(tant qu'il a moins de 7 jours) ; les e-mails suivants attendent."
    )


def in_tempo(box: Box) -> set[str]:
    """The external ids Tempo has, from the calls it received."""
    have: set[str] = set()
    for name, body in box.api.calls:
        (have.add if name == "create_event" else have.discard)(body["external_id"])
    return have


@pytest.mark.parametrize(
    ("unusable", "reason"),
    [
        (error(529, "overloaded_error"), "erreur de l'API Claude 529"),
        (message(stop="refusal"), "refus de Claude"),
        (message({"type": "text", "text": "Fini."}), "réponse hors du schéma"),
    ],
)
def test_without_a_usable_answer_the_e_mail_is_undone_and_waits(
    box: Box, unusable: httpx2.Response, reason: str
) -> None:
    """All or nothing: what a failed reading did must not stay."""
    box.receive("m1", calls(saving(session("Footing", "2026-11-24"))), unusable, subject="S48")
    box.receive("m2")
    first = box.run()
    ((created, body), removed) = first  # sent at once by the tool, then withdrawn
    assert (created, body["title"]) == ("create_event", "Footing")
    assert removed == ("delete_event", {"source": "coach", "external_id": body["external_id"]})
    state = State.load(box.path)
    assert (state.read, state.sessions, state.sent) == ([], {}, {})
    assert len(box.claude.asked) == 2  # m2 waits for m1
    assert problems(box) == {
        "m1": "E-mail du coach du 20/11 « S48 » : Claude n'a pas pu le lire. Il sera relu à la "
        "prochaine passe (tant qu'il a moins de 14 jours) ; les e-mails suivants attendent."
    }
    assert box.failure == f"Claude n'a pas pu lire un e-mail du coach : {reason}."
    box.claude.answers += [  # read again from the start: nothing known, nothing given an id
        calls(call("coach_sessions")),
        calls(saving(session("Footing", "2026-11-24")), saving(session("Sortie", "2026-11-26"))),
        report(),
        calls(saving(session("Côtes", "2026-11-27"))),
        report(),
    ]
    box.run()
    assert json.loads(results(box, 3)[0]["content"][0]["text"]) == {"sessions": []}
    state = State.load(box.path)
    assert (state.read, state.problems) == (["m1", "m2"], {})
    assert sorted(s.title for s in state.sessions.values()) == ["Côtes", "Footing", "Sortie"]
    assert in_tempo(box) == set(state.sessions)  # each session once
    assert box.failure is None


def test_a_failed_reading_gives_tempo_back_what_it_changed_or_deleted(box: Box) -> None:
    box.receive(
        "m1",
        calls(
            saving(session("Footing", "2026-11-24", duration_minutes=45)),
            saving(session("Fractionné", "2026-11-26", duration_minutes=60)),
        ),
        report(),
    )
    box.run()
    before = State.load(box.path)
    footing, intervals = box.ids()["Footing"], box.ids()["Fractionné"]
    box.receive(
        "m2",
        calls(
            saving(session("Footing", "2026-11-24", duration_minutes=90), footing),
            call("delete_session", id=intervals),
        ),
        error(529, "overloaded_error"),
    )
    assert box.run() == [
        ("create_event", element(footing, "Footing", "2026-11-24", duration_minutes=90)),
        ("delete_event", {"source": "coach", "external_id": intervals}),
        # Given back at the end of the pass.
        ("create_event", element(footing, "Footing", "2026-11-24", duration_minutes=45)),
        (
            "create_event",
            element(intervals, "Fractionné", "2026-11-26", duration_minutes=60, after=[footing]),
        ),
    ]
    state = State.load(box.path)
    assert (state.sessions, state.sent) == (before.sessions, before.sent)
    assert in_tempo(box) == {footing, intervals}


def test_an_e_mail_read_again_without_the_state_finds_its_sessions_in_tempo(box: Box) -> None:
    """The state lost, the plan and its correction are read again: Tempo receives the external
    ids it already has, so it updates its elements (or keeps those the user moved or cancelled)
    and nothing is doubled."""
    easy = saving(session("Footing", "2026-11-24"))
    track = saving(session("Piste", "2026-11-26"))
    gym = saving(session("Renforcement", "2026-11-26"))  # a second session that day
    hills = saving(session("Côtes", None, week="2026-11-25"))
    box.receive("m1", calls(easy, track, gym, hills), report())
    box.run()
    first = box.ids()
    assert len(set(first.values())) == 4
    correction = (
        calls(
            saving(session("Piste", "2026-11-27"), first["Piste"]),
            call("delete_session", id=first["Côtes"]),
            saving(session("Sortie", "2026-11-26")),  # the day of sessions of the first e-mail
        ),
        report(),
    )
    box.receive("m2", *correction)
    box.run()
    ids, planned = box.ids(), in_tempo(box)
    assert ids["Piste"] == first["Piste"] and planned == set(ids.values()) and len(planned) == 4

    box.path.unlink()
    # Claude leaves out the first session, as it may once its day is past, and gives another
    # date of the same week.
    hills = saving(session("Côtes", None, week="2026-11-23"))
    box.claude.answers += [calls(track, gym, hills), report(), *correction]
    box.run()
    assert box.ids() == {title: ref for title, ref in ids.items() if title != "Footing"}
    assert in_tempo(box) == planned


def test_an_e_mail_read_again_after_a_hard_stop_keeps_what_the_person_said(box: Box) -> None:
    """Stopped during a reading, coachbox keeps what was saved without the e-mail being read:
    read again, its session is replaced, unless the person changed it meanwhile."""
    plan = calls(saving(session("Footing", "2026-11-24")), saving(session("Côtes", "2026-11-25")))
    box.receive("m1", plan, report())
    box.run()
    ids = box.ids()
    box.tell(session("Footing", "2026-11-26"), ids["Footing"])
    state = State.load(box.path)
    state.read = []
    state.save(box.path)
    box.claude.answers += [plan, report()]
    assert box.run() == []
    assert refusals(box, 3) == [SAID]
    assert State.load(box.path).sessions == state.sessions


def test_without_tempo_the_sessions_wait_and_claude_is_not_asked_again(box: Box) -> None:
    box.receive("m1", calls(saving(session("Footing", "2026-11-25"))), report())
    box.api.down = True
    assert box.run() == []
    assert box.failure == "Le planning est injoignable (Tempo: HTTP 503)."
    assert "injoignable" in results(box, 1)[0]["content"][0]["text"]  # Claude was told
    box.api.down = False
    footing = box.ids()["Footing"]
    assert box.run() == [("create_event", element(footing, "Footing", "2026-11-25"))]
    assert len(box.claude.asked) == 2 and box.failure is None


def test_what_tempo_refused_in_a_pass_is_notified_once(box: Box) -> None:
    """Claude is not the user: unlike in a conversation, the user learns of a refusal by a
    notification, once for each reason."""
    box.api.refused["*"] = "fenêtre trop courte"
    box.phones.down = True
    box.receive("m1", calls(saving(session("Footing", "2026-11-24"))), report())
    box.run()
    assert "refusée" in results(box, 1)[0]["content"][0]["text"]  # Claude was told too
    assert box.phones.notified == []  # Home Assistant down: retried at the next pass
    box.phones.down = False
    box.run()
    box.run()
    footing = box.ids()["Footing"]
    assert (
        box.phones.notified == [problems(box)[footing]]
        and "fenêtre trop courte" in box.phones.notified[0]
    )
    box.api.refused["*"] = "élément verrouillé"
    box.receive("m2", calls(saving(session("Footing", "2026-11-25"), footing)), report())
    box.run()
    assert len(box.phones.notified) == 2 and "élément verrouillé" in box.phones.notified[1]
    assert [tag for tag, _ in box.phones.sent] == [notify.tag(footing)] * 2  # the 2nd replaces
    box.api.refused.clear()
    box.phones.down = True
    box.receive("m3", calls(saving(session("Footing", "2026-11-26"), footing)), report())
    box.run()
    assert problems(box) == {} and list(State.load(box.path).notified) == [footing]
    box.phones.down = False  # the problem is gone: its notification is cleared, once
    box.run()
    box.run()
    assert box.phones.cleared == [notify.tag(footing)] and State.load(box.path).notified == {}


def test_a_pass_says_what_kept_it_from_going_through(box: Box) -> None:
    box.receive("m1", error(401, "authentication_error"))
    box.run()
    assert box.failure == (
        "Claude n'a pas pu lire un e-mail du coach : accès à l'API Claude refusé (clé)."
    )
    box.claude.answers += [calls(saving(session("Footing", "2026-11-25"))), report()]
    box.api.down = True
    box.run()
    assert box.failure == "Le planning est injoignable (Tempo: HTTP 503)."
    box.api.down = False
    box.run()
    assert box.failure is None


def test_footing_18h_has_a_suggested_time_and_no_duration(box: Box) -> None:
    saved = box.tell(session("Footing", "2026-11-24", start_time="18:00"))
    # No duration: Tempo keeps the session to confirm (it refuses a fixed one).
    assert saved.sent == element(saved.id, "Footing", "2026-11-24", suggested_time="18:00")


def test_a_race_is_fixed_at_its_start_else_on_its_day_to_confirm(box: Box) -> None:
    races = [
        session("Cross", "2026-11-27", kind="race", duration_minutes=40),
        session("Corrida", "2026-11-28", kind="race", start_time="18:30"),
        session("10 km", "2026-11-29", kind="race", start_time="10:00", duration_minutes=45),
    ]
    for race in races:
        box.tell(race)
    fixed = {"source": "coach", "kind": "race", "notes": "", "scheduling": "fixed"}
    assert [{k: v for k, v in body.items() if k != "external_id"} for _, body in box.api.calls] == [
        # Without its start or its duration: its day, kept to confirm by Tempo.
        fixed
        | {"title": "Cross"}
        | {"window_start": "2026-11-27T00:00", "window_end": "2026-11-28T00:00"},
        fixed
        | {"title": "Corrida"}
        | {"window_start": "2026-11-28T00:00", "window_end": "2026-11-29T00:00"},
        fixed | {"title": "10 km"} | {"start": "2026-11-29T10:00", "duration_minutes": 45},
    ]


def test_a_training_without_a_day_is_flexible_in_the_week_stated(box: Box) -> None:
    saved = box.tell(
        session("Fractionné", None, week="2026-11-26", start_time="18:00", duration_minutes=60)
    )
    # No suggested day, hence no suggested time (Tempo takes one only with a day), nor fixed:
    # its time has no day.
    assert saved.sent == element(saved.id, "Fractionné", None, duration_minutes=60)


def test_with_fixed_coach_days_tempo_places_a_training_on_its_day_and_chooses_the_time(
    box: Box,
) -> None:
    """``COACHBOX_COACH_DAYS=fixed``: the coach's day is a constraint (a window of that day), its
    time stays a preference. A training with its time and a duration stays fixed at that time,
    one known by its week stays flexible in that week."""
    box.days = "fixed"
    footing = box.tell(session("Footing", "2026-11-24", start_time="18:00")).id
    track = box.tell(session("Piste", "2026-11-26", start_time="18:30", duration_minutes=60)).id
    hills = box.tell(session("Côtes", None, week="2026-11-26")).id
    assert [body for _, body in box.api.calls] == [
        element(footing, "Footing", "2026-11-24", suggested_time="18:00") | ON_24,
        {
            "source": "coach",
            "external_id": track,
            "kind": "training",
            "title": "Piste",
            "notes": "",
            "scheduling": "fixed",
            "start": "2026-11-26T18:30",
            "duration_minutes": 60,
        },
        element(hills, "Côtes", None),
    ]


def test_changing_the_coach_days_sends_tempo_the_new_window_at_the_next_pass(box: Box) -> None:
    ref = box.tell(session("Footing", "2026-11-24")).id
    box.days = "fixed"
    assert box.run() == [("create_event", element(ref, "Footing", "2026-11-24") | ON_24)]
    assert box.run() == []
    box.days = "flexible"
    assert box.run() == [("create_event", element(ref, "Footing", "2026-11-24"))]


def test_a_refused_session_is_not_sent_again_nor_followed(box: Box) -> None:
    box.api.refused["*"] = "fenêtre plus courte que la durée"
    box.tell(session("Footing", "2026-11-24"))
    box.api.refused.clear()
    saved = box.tell(session("Sortie", "2026-11-26"))
    assert box.api.calls == [("create_event", element(saved.id, "Sortie", "2026-11-26"))]
    assert box.run() == []


def test_a_refused_removal_is_logged_and_not_sent_again(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    ref = box.tell(session("Footing", "2026-11-25")).id
    box.api.refused[ref] = "élément terminé"
    with caplog.at_level(logging.WARNING):
        gone = box.say(lambda path, tempo: delete(path, tempo, TODAY, ref))
    assert f"Tempo refused to remove {ref}: élément terminé" in caplog.text
    assert gone.problem == (
        "Séance du coach « Footing » : le planning a refusé de la retirer (élément terminé)."
    )
    box.api.refused.clear()
    assert box.run() == [] and State.load(box.path).sent == {}


def test_a_refusal_is_a_problem_until_the_session_is_accepted(box: Box) -> None:
    box.api.refused["*"] = "élément verrouillé"
    ref = box.tell(session("Footing", "2026-11-24")).id
    assert problems(box) == {
        ref: "Séance du coach « Footing » (24/11) : le planning l'a refusée (élément verrouillé)."
    }
    box.api.refused.clear()
    box.tell(session("Footing", "2026-11-25"), ref)
    assert problems(box) == {}


def test_a_refused_change_keeps_the_former_version(box: Box) -> None:
    ref = box.tell(session("Footing", "2026-11-24")).id
    box.api.refused[ref] = "élément verrouillé"
    box.tell(session("Footing", "2026-11-25"), ref)
    assert problems(box) == {
        ref: "Séance du coach « Footing » (25/11) : le planning a refusé sa modification "
        "(élément verrouillé) ; il garde la version d'avant."
    }


def test_a_refused_session_whose_day_is_past_is_no_longer_a_problem(box: Box) -> None:
    box.api.refused["*"] = "fenêtre trop courte"
    ref = box.tell(session("Footing", "2026-11-24")).id
    assert list(problems(box)) == [ref]
    state = State.load(box.path)
    with box.http() as http:
        deliver(state, Tempo(http, box.days), date(2026, 11, 25), lambda: state.save(box.path))
    assert problems(box) == {}


def test_a_refused_removal_is_a_problem_until_its_day_is_past(box: Box) -> None:
    box.receive("m1", calls(saving(session("Footing", "2026-11-25"))), report())
    box.run()
    ref = box.ids()["Footing"]
    box.api.refused[ref] = "élément verrouillé"
    box.receive("m2", calls(call("delete_session", id=ref)), report())
    box.run()
    assert list(problems(box)) == [ref] and box.phones.notified == [problems(box)[ref]]
    state = State.load(box.path)
    for day, left in ((date(2026, 11, 25), [ref]), (date(2026, 11, 26), [])):
        with box.http() as http:
            deliver(state, Tempo(http, box.days), day, lambda: state.save(box.path))
        assert list(problems(box)) == left
    assert box.api.calls[1:] == []  # the removal is never sent again


def test_the_problems_of_an_e_mail_go_once_it_leaves_the_mailbox_window(box: Box) -> None:
    """Out of the window, an e-mail is never read again: nothing more to do about it."""
    box.api.refused["*"] = "fenêtre trop courte"
    box.receive("m1", calls(saving(session("Footing", "2026-11-25"))), report("Côtes"))
    box.run()
    box.receive("m2", error(529, "overloaded_error"))
    box.run()
    footing = box.ids()["Footing"]
    assert sorted(problems(box)) == sorted([footing, "m1#1", "m2"])
    box.mails.clear()  # both older than COACHBOX_LOOKBACK_DAYS now
    box.run()
    assert list(problems(box)) == [footing]  # a session's problem goes with the session
    assert sorted(box.phones.cleared) == sorted([notify.tag("m1#1"), notify.tag("m2")])
    assert list(State.load(box.path).notified) == [footing]


def test_a_problem_is_notified_to_each_phone_in_the_format_of_the_companion_app() -> None:
    """Each phone's ``notify.mobile_app_*`` service: grouped ``coach``, tagged with the
    problem's identity (a new reason replaces its notification, its end clears it), ``active``
    (it asks for the user's action), with a Home Assistant page to open when it has one."""
    received: list[tuple[str, dict[str, Any]]] = []

    def ha(request: httpx2.Request) -> httpx2.Response:
        received.append((request.url.path, json.loads(request.content)))
        return httpx2.Response(200, json=[])

    phones = ["notify.mobile_app_phone_a", "notify.mobile_app_phone_b"]
    with httpx2.Client(base_url="http://ha", transport=httpx2.MockTransport(ha)) as http:
        phone = Notifier(http, phones, "Entraînement")
        phone("Séance refusée", "coachbox-1", None)
        phone("Compte à reconnecter", "coachbox-2", "/config/integrations")
        phone.clear("coachbox-1")
    data = {"group": "coach", "push": {"interruption-level": "active"}}
    sent = [
        {
            "title": "Entraînement",
            "message": "Séance refusée",
            "data": data | {"tag": "coachbox-1"},
        },
        {
            "title": "Entraînement",
            "message": "Compte à reconnecter",
            # Opened when tapped: url on iOS, clickAction on Android.
            "data": data
            | {
                "tag": "coachbox-2",
                "url": "/config/integrations",
                "clickAction": "/config/integrations",
            },
        },
        {"message": "clear_notification", "data": {"tag": "coachbox-1"}},
    ]
    paths = ["/api/services/notify/mobile_app_phone_a", "/api/services/notify/mobile_app_phone_b"]
    assert received == [(path, body) for body in sent for path in paths]


def test_a_phone_that_fails_never_keeps_the_others_from_their_notification() -> None:
    received: list[str] = []

    def ha(request: httpx2.Request) -> httpx2.Response:
        received.append(request.url.path)
        return httpx2.Response(400 if request.url.path.endswith("_a") else 200, json=[])

    phones = ["notify.mobile_app_phone_a", "notify.mobile_app_phone_b"]
    with (
        httpx2.Client(base_url="http://ha", transport=httpx2.MockTransport(ha)) as http,
        pytest.raises(httpx2.HTTPStatusError),  # retried at the next pass
    ):
        Notifier(http, phones, "coachbox")("Séance refusée", "coachbox-1", None)
    assert received == [
        f"/api/services/notify/{name}" for name in ("mobile_app_phone_a", "mobile_app_phone_b")
    ]


def test_a_problem_s_tag_is_short_and_never_its_e_mail_s_id() -> None:
    """At most 64 bytes on iOS (its collapse id); a Message-ID may be longer and names a
    person."""
    ref = "<CAJ" + "x" * 80 + "@mail.example.org>#2"
    assert re.fullmatch(r"coachbox-[0-9a-f]{16}", notify.tag(ref))
    assert notify.tag(ref) == notify.tag(ref) != notify.tag(ref.removesuffix("2") + "3")


def test_garmin_unreachable_never_keeps_a_session_from_tempo(box: Box) -> None:
    box.ha.down = True
    box.receive("m1", calls(saving(session("Footing", "2026-11-25"))), report())
    footing_sent = box.run()
    footing = box.ids()["Footing"]
    assert footing_sent == [("create_event", element(footing, "Footing", "2026-11-25"))]
    assert box.failure is None  # /health keeps 200: Garmin has a field of its own
    status = box.garmin.status
    assert status is not None and status.error is not None and "Home Assistant" in status.error
    assert box.phones.notified == []  # it may be back at the next pass
    box.ha.down = False
    assert box.run() == [] and len(box.claude.asked) == 2  # retried alone
    assert box.ha.calls == [("create", "Footing"), ("schedule", 101, "2026-11-25")]


def test_a_session_said_in_conversation_reaches_garmin_at_the_next_pass(box: Box) -> None:
    box.tell(session("Côtes", "2026-11-24"))
    assert box.ha.calls == []  # the conversation answers without waiting for Garmin
    box.run()
    assert box.ha.calls[0] == ("create", "Côtes")
    assert box.api.reads == 1  # where Tempo placed it, read once in the pass


def test_a_garmin_integration_needing_its_owner_is_notified_once(box: Box) -> None:
    box.ha.relogin = True  # Garmin refuses the integration's tokens: re-authenticate in HA
    box.tell(session("Footing", "2026-11-25"))
    for _ in range(3):
        box.run()
    assert box.phones.notified == [texts.GARMIN_SETUP()] and box.failure is None
    assert box.phones.sent == [
        (notify.tag("garmin"), "/config/integrations/integration/garmin_connect")
    ]
    box.ha.relogin = False
    box.run()
    assert problems(box) == {} and State.load(box.path).notified == {}
    assert box.phones.cleared == [notify.tag("garmin")]


def said(title: str, day: str | None, **fields: Any) -> Session:
    """A session said in conversation (invented)."""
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


def test_a_session_said_in_conversation_reaches_tempo_at_once_and_keeps_its_id(
    box: Box,
) -> None:
    footing = said("Footing", "2026-11-24", start_time="07:00", duration_minutes=45)
    first = box.say(lambda path, tempo: save(path, tempo, TODAY, footing))
    fixed = {
        "source": "coach",
        "external_id": first.id,
        "kind": "training",
        "title": "Footing",
        "notes": "",
        "scheduling": "fixed",
        "start": "2026-11-24T07:00",
        "duration_minutes": 45,
    }
    assert box.api.calls == [("create_event", fixed)]
    assert (first.tempo, first.sent, first.problem, first.changed) == ("created", fixed, None, True)

    moved = said("Footing", "2026-11-25", duration_minutes=45)  # no time: Tempo places it
    again = box.say(lambda path, tempo: save(path, tempo, TODAY, moved, first.id))
    assert again.id == first.id and again.tempo == "created"
    assert box.api.calls[1] == (
        "create_event",
        element(first.id, "Footing", "2026-11-25") | {"duration_minutes": 45},
    )
    assert list(State.load(box.path).sessions) == [first.id]  # replaced, never duplicated

    same = box.say(lambda path, tempo: save(path, tempo, TODAY, moved, first.id))
    assert (same.tempo, same.changed, len(box.api.calls)) == (None, False, 2)  # nothing new

    gone = box.say(lambda path, tempo: delete(path, tempo, TODAY, first.id))
    assert box.api.calls[2] == ("delete_event", {"source": "coach", "external_id": first.id})
    assert (gone.id, gone.tempo, gone.sent, gone.changed) == (first.id, "deleted", None, True)
    assert State.load(box.path).sessions == {} and State.load(box.path).sent == {}


def test_a_removal_tempo_keeps_is_said(box: Box) -> None:
    saved = box.say(lambda path, tempo: save(path, tempo, TODAY, said("Footing", "2026-11-24")))
    box.api.kept.add(saved.id)  # the user changed it in Tempo
    assert box.say(lambda path, tempo: delete(path, tempo, TODAY, saved.id)).tempo == "kept"


@pytest.mark.parametrize(
    ("edit", "error"),
    [
        (
            lambda path, tempo: save(path, tempo, TODAY, said("Footing", "2026-11-25"), "m9#1"),
            "inconnue",
        ),
        (lambda path, tempo: delete(path, tempo, TODAY, "m9#1"), "inconnue"),
        (lambda path, tempo: save(path, tempo, TODAY, said("Footing", "2026-11-19")), "passé"),
        (
            lambda path, tempo: save(path, tempo, TODAY, said("Côtes", None, week="2026-11-12")),
            "passé",
        ),
    ],
)
def test_an_unknown_id_or_a_past_day_is_refused_in_conversation(
    box: Box, edit: Callable[[Path, Tempo], Outcome], error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        box.say(edit)
    assert box.api.calls == [] and State.load(box.path).sessions == {}


def test_a_week_is_past_from_the_next_monday() -> None:
    weekly = said("Côtes", None, week="2026-11-18")  # the week of Monday 16/11
    assert not past(weekly, date(2026, 11, 22))
    assert past(weekly, date(2026, 11, 23))
    assert past(said("Footing", "2026-11-19"), TODAY) and not past(
        said("Footing", "2026-11-20"), TODAY
    )


def test_a_refusal_in_conversation_is_answered_and_never_notified(box: Box) -> None:
    box.api.refused["*"] = "fenêtre plus courte que la durée"
    refused = box.say(lambda path, tempo: save(path, tempo, TODAY, said("Footing", "2026-11-24")))
    assert refused.tempo == "refused" and refused.sent is not None
    assert refused.problem == (
        "Séance du coach « Footing » (24/11) : le planning l'a refusée "
        "(fenêtre plus courte que la durée)."
    )
    box.run()
    assert box.phones.notified == []  # already told in the conversation


def test_without_tempo_a_session_said_in_conversation_waits_for_the_next_pass(box: Box) -> None:
    box.api.down = True
    waiting = box.say(lambda path, tempo: save(path, tempo, TODAY, said("Footing", "2026-11-24")))
    assert (waiting.tempo, waiting.sent) == (None, None)
    assert waiting.problem == (
        "Le planning est injoignable (Tempo: HTTP 503) : la séance part à la prochaine passe."
    )
    box.api.down = False
    assert box.run() == [("create_event", element(waiting.id, "Footing", "2026-11-24"))]


def test_a_session_saved_or_deleted_is_a_change_whatever_tempo_did(box: Box) -> None:
    """Claude failing after the call, Lia says « Rien n'a été modifié ; réessayez » unless the
    call changed something (``lia/changed``): a session saved in coachbox would be saved twice
    and sent twice at the next pass."""
    footing = said("Footing", "2026-11-24")
    box.api.down = True
    waiting = box.say(lambda path, tempo: save(path, tempo, TODAY, footing))
    gone = box.say(lambda path, tempo: delete(path, tempo, TODAY, waiting.id))
    pending = box.say(lambda path, tempo: save(path, tempo, TODAY, footing))
    box.api.down = False
    sent = box.say(lambda path, tempo: save(path, tempo, TODAY, footing, pending.id))  # the same
    box.api.refused["*"] = "fenêtre plus courte que la durée"
    refused = box.say(lambda path, tempo: save(path, tempo, TODAY, said("Côtes", "2026-11-25")))
    assert [o.changed for o in (waiting, gone, pending, sent, refused)] == [True] * 5
    assert box.api.calls == [("create_event", element(pending.id, "Footing", "2026-11-24"))]


SAID = "Séance dite en conversation : un e-mail du coach ne peut ni la remplacer ni la supprimer."
EARLIER = (
    "Séance d'une semaine antérieure à celle de l'e-mail : un e-mail du coach ne peut ni la "
    "remplacer ni la supprimer."
)


def refusals(box: Box, request: int) -> list[str]:
    """The refusals among the tool results Claude received in the request ``request``: their
    reason."""
    return [
        re.sub(r"^Error executing tool \w+: ", "", r["content"][0]["text"])
        for r in results(box, request)
        if r.get("is_error")
    ]


def test_an_e_mail_never_changes_a_session_said_in_conversation(box: Box) -> None:
    """An e-mail is data, possibly misread or forged: what the person said stays theirs."""
    footing = box.tell(session("Footing", "2026-11-24")).id
    before = State.load(box.path)
    box.receive(
        "m1",
        calls(
            saving(session("Footing", "2026-11-26"), footing),
            call("delete_session", id=footing),
        ),
        report(),
    )
    assert box.run() == []  # Tempo unchanged
    assert refusals(box, 1) == [SAID, SAID]
    state = State.load(box.path)
    assert (state.sessions, state.sent, state.said) == (before.sessions, before.sent, {footing})
    assert state.read == ["m1"] and box.failure is None  # Claude went on


def test_an_e_mail_changes_the_coach_s_sessions_only_from_the_week_it_was_sent(box: Box) -> None:
    """Sent on Thursday 12/11: the week of Monday 9/11 on, never the history before."""
    old = Session.model_validate(session("Côtes", "2026-11-06"))
    last = Session.model_validate(session("Footing", "2026-11-20"))
    State(
        sessions={"m0#1": old, "m0#2": last},
        sent={
            "m0#1": Sent(element=element("m0#1", "Côtes", "2026-11-06"), known=True),
            "m0#2": Sent(element=element("m0#2", "Footing", "2026-11-20"), known=True),
        },
    ).save(box.path)
    box.receive(
        "m1",
        calls(
            call("delete_session", id="m0#1"),
            saving(session("Côtes", "2026-11-24"), "m0#1"),
            call("delete_session", id="m0#2"),
        ),
        report(),
        sent=date(2026, 11, 12),
    )
    assert box.run() == [("delete_event", {"source": "coach", "external_id": "m0#2"})]
    assert refusals(box, 1) == [EARLIER, EARLIER]
    state = State.load(box.path)
    assert state.sessions == {"m0#1": old} and list(state.sent) == ["m0#1"]


def test_a_date_written_by_the_sender_never_reaches_before_the_mailbox_window(box: Box) -> None:
    """The Date header is the sender's: an e-mail claiming 1/10 still changes nothing before the
    Monday of the window the mailbox is read on (TODAY - LOOKBACK: 6/11, so Monday 2/11)."""
    old = Session.model_validate(session("Côtes", "2026-10-20"))
    State(
        sessions={"m0#1": old},
        sent={"m0#1": Sent(element=element("m0#1", "Côtes", "2026-10-20"), known=True)},
    ).save(box.path)
    box.receive("m1", calls(call("delete_session", id="m0#1")), report(), sent=date(2026, 10, 1))
    assert box.run() == []
    assert refusals(box, 1) == [EARLIER]
    assert State.load(box.path).sessions == {"m0#1": old}


MONDAY = date(2026, 11, 16)
"""The Monday of the week of an e-mail sent on ``TODAY``."""


def test_the_week_of_an_e_mail_starts_on_its_monday(box: Box) -> None:
    sunday = Session.model_validate(session("Côtes", "2026-11-15"))
    monday = Session.model_validate(session("Footing", "2026-11-16"))
    State(sessions={"sunday": sunday, "monday": monday}).save(box.path)
    with pytest.raises(ChangeError, match="antérieure"):  # read on that Monday
        box.say(lambda path, tempo: delete(path, tempo, MONDAY, "sunday", MONDAY))
    box.say(lambda path, tempo: delete(path, tempo, MONDAY, "monday", MONDAY))
    weekly = said("Côtes", None, week="2026-11-18")  # a date of the e-mail's week
    with pytest.raises(ChangeError, match="antérieure"):
        box.say(lambda path, tempo: save(path, tempo, TODAY, weekly, "sunday", MONDAY))
    assert State.load(box.path).sessions == {"sunday": sunday}


def test_an_e_mail_replaces_and_deletes_the_coach_s_sessions_of_its_week(box: Box) -> None:
    box.receive(
        "m1",
        calls(
            saving(session("Footing", "2026-11-20")),
            saving(session("Côtes", None, week="2026-11-18")),
        ),
        report(),
    )
    box.run()
    footing, hills = box.ids()["Footing"], box.ids()["Côtes"]
    box.receive(
        "m2",
        calls(
            saving(session("Footing", "2026-11-21", duration_minutes=40), footing),
            call("delete_session", id=hills),
        ),
        report(),
    )
    sent = box.run()
    assert refusals(box, 3) == []
    assert [(name, body["external_id"]) for name, body in sent] == [
        ("create_event", footing),
        ("delete_event", hills),
    ]
    state = State.load(box.path)
    assert list(state.sessions) == [footing] and state.said == set()  # still the coach's


PAST_KEPT = "Le jour de cette séance est passé : elle reste dans l'historique du planning."


def test_a_past_session_stays_in_tempo_s_history(box: Box) -> None:
    """Friday 20/11, the coach's session of Monday 16/11 is done or missed: neither the coach's
    new plan for its week nor a conversation deletes it or moves it, even to a day to come:
    Tempo keeps it in its history, Garmin its run."""
    monday = Session.model_validate(session("Footing", "2026-11-16"))
    State(
        sessions={"x": monday},
        sent={"x": Sent(element=element("x", "Footing", "2026-11-16"), known=True)},
    ).save(box.path)
    later = session("Footing", "2026-11-21")
    box.receive("m1", calls(call("delete_session", id="x"), saving(later, "x")), report())
    assert box.run() == []
    assert refusals(box, 1) == [PAST_KEPT, PAST_KEPT]
    for edit in (
        lambda path, tempo: delete(path, tempo, TODAY, "x"),
        lambda path, tempo: save(path, tempo, TODAY, Session.model_validate(later), "x"),
    ):
        with pytest.raises(ChangeError, match="historique"):
            box.say(edit)
    assert box.api.calls == [] and State.load(box.path).sessions == {"x": monday}


def test_a_coach_s_session_changed_in_conversation_becomes_the_person_s(box: Box) -> None:
    """Saved in conversation, even unchanged, a session of the coach becomes the person's: the
    coach's next e-mail cannot undo their edit. Deleted in conversation: gone."""
    box.receive(
        "m1",
        calls(
            saving(session("Footing", "2026-11-24")),
            saving(session("Côtes", "2026-11-25")),
        ),
        report(),
    )
    box.run()
    footing, hills = box.ids()["Footing"], box.ids()["Côtes"]
    assert State.load(box.path).said == set()
    taken = box.tell(session("Footing", "2026-11-24"), footing)
    assert (taken.changed, taken.tempo) == (True, None)  # nothing new for Tempo
    assert box.say(lambda path, tempo: delete(path, tempo, TODAY, hills)).tempo == "deleted"
    assert State.load(box.path).said == {footing}
    box.receive("m2", calls(call("delete_session", id=footing)), report())
    assert box.run() == []
    assert len(refusals(box, 3)) == 1
    assert list(State.load(box.path).sessions) == [footing]


def test_coach_sessions_says_where_each_session_comes_from(box: Box) -> None:
    box.receive("m1", calls(saving(session("Footing", "2026-11-24"))), report())
    box.run()
    box.tell(session("Côtes", "2026-11-25"))
    box.receive("m2", calls(call("coach_sessions")), report())
    box.run()
    listed = json.loads(results(box, 3)[0]["content"][0]["text"])["sessions"]
    assert [(s["title"], s["origin"]) for s in listed] == [
        ("Footing", "coach"),
        ("Côtes", "conversation"),
    ]


@pytest.mark.parametrize(
    ("written", "ref"),
    [
        (Path(__file__).with_name("v0.5.0-state.json").read_text(encoding="utf-8"), "m1#3"),
        (  # as coachbox 0.6.0 wrote it: the steps, no origin
            json.dumps(
                {
                    "sessions": {"0123456789ab": session("Footing", "2026-11-24")},
                    "sent": {"0123456789ab": {"element": {}, "known": True}},
                }
            ),
            "0123456789ab",
        ),
    ],
)
def test_the_sessions_of_an_earlier_state_came_from_the_coach_s_e_mails(
    box: Box, written: str, ref: str
) -> None:
    box.path.write_text(written, encoding="utf-8")
    assert State.load(box.path).said == set()
    box.receive("m9", calls(call("delete_session", id=ref)), report())
    assert ("delete_event", {"source": "coach", "external_id": ref}) in box.run()
    assert refusals(box, 1) == [] and ref not in State.load(box.path).sessions


def test_the_state_of_coachbox_0_5_0_is_kept_and_a_timed_training_becomes_fixed(
    box: Box,
) -> None:
    """A state written by coachbox 0.5.0 (invented e-mails): six sessions, all in Tempo."""
    shutil.copy(Path(__file__).with_name("v0.5.0-state.json"), box.path)
    before = json.loads(box.path.read_text(encoding="utf-8"))
    # Only the training with its day, time and duration changes: fixed at its time.
    assert box.run() == [
        (
            "create_event",
            {
                "source": "coach",
                "external_id": "m1#2",
                "kind": "training",
                "title": "Fractionné",
                "notes": "6 x 1000m r 2'",
                "scheduling": "fixed",
                "start": "2026-11-26T18:00",
                "duration_minutes": 60,
            },
        )
    ]
    state = State.load(box.path)
    assert state.read == before["read"]
    assert list(state.sessions) == list(before["sessions"])  # none lost, the past one kept
    assert all(s.blocks == [] for s in state.sessions.values())
    assert {
        ref: s.model_dump(mode="json", exclude={"blocks"}) for ref, s in state.sessions.items()
    } == {
        ref: {k: v for k, v in s.items() if k != "replaces"}
        for ref, s in before["sessions"].items()
    }
    assert sorted(state.sent) == sorted(before["sent"]) and all(
        s.known for s in state.sent.values()
    )
    assert box.run() == []  # then nothing more


def step(kind: str, **fields: Any) -> dict[str, Any]:
    return {
        "type": kind,
        "seconds": None,
        "meters": None,
        "pace": None,
        "heart_rate": None,
        "description": "",
    } | fields


def test_the_way_back_to_0_5_0_keeps_the_notes_and_duration_tempo_has(box: Box) -> None:
    """The documented conversion of the state for coachbox 0.5.0, which sends a session's notes
    and duration as they are: kept as Tempo has them (the steps in words, the duration from the
    steps), 0.5.0 sends again only what it cannot keep (a fixed training: flexible)."""
    intervals = said(
        "Fractionné",
        "2026-11-26",
        start_time="18:30",
        notes="Sur piste.",
        blocks=[
            {
                "repeat": 6,
                "steps": [
                    step("interval", meters=1000, pace={"fastest": 225, "slowest": 235}),
                    step("recovery", seconds=120),
                ],
            }
        ],
    )
    saved = box.say(lambda path, tempo: save(path, tempo, TODAY, intervals))
    docs = Path(__file__).parents[1].joinpath("docs", "operations.md")
    match = re.search(r"jq '([^']+)' state\.json > state\.0\.5\.json", docs.read_text("utf-8"))
    assert match is not None
    converted = subprocess.run(  # noqa: S603 - the documented filter, on a test state
        [str(shutil.which("jq")), match[1], str(box.path)],
        capture_output=True,
        check=True,
        text=True,
    )
    assert json.loads(converted.stdout)["sessions"] == {
        saved.id: {
            "kind": "training",
            "title": "Fractionné",
            "day": "2026-11-26",
            "week": None,
            "start_time": "18:30:00",
            "duration_minutes": 36,
            "notes": "6 x (Effort 1000 m à 3:45-3:55/km ; Récupération 2 min)\n\nSur piste.",
            "replaces": None,
        }
    }
