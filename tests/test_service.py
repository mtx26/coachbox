"""A pass with simulated Gemini answers and a simulated Tempo API: what Tempo receives; a
session saved or deleted in conversation; the state of coachbox 0.5.0."""

import json
import logging
import re
import shutil
import subprocess
from collections.abc import Callable
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx2
import pytest
from google.genai import errors

from coachbox import coach
from coachbox.coach import Reading
from coachbox.gemini import Gemini
from coachbox.mail import Mail
from coachbox.notify import Notifier
from coachbox.service import Outcome, State, delete, deliver, past, run_once, save
from coachbox.session import Session
from coachbox.tempo import Tempo

TODAY = date(2026, 11, 20)  # a Friday
WEEK = {"window_start": "2026-11-23T00:00", "window_end": "2026-11-30T00:00"}


def session(title: str, day: str | None, **fields: Any) -> dict[str, Any]:
    return {
        "kind": "training",
        "title": title,
        "day": day,
        "week": None,
        "start_time": None,
        "duration_minutes": None,
        "notes": "",
        "replaces": None,
    } | fields


def answer(*sessions: dict[str, Any], cancelled: tuple[str, ...] = ()) -> str:
    return json.dumps({"sessions": list(sessions), "cancelled": list(cancelled)})


class Models:
    """``client.models`` of google-genai: the answers given in turn, the prompts and
    configurations received."""

    def __init__(self) -> None:
        self.answers: list[str | Exception] = []
        self.prompts: list[str] = []
        self.configs: list[Any] = []

    def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
        self.prompts.append(contents)
        self.configs.append(config)
        given = self.answers.pop(0)
        if isinstance(given, Exception):
            raise given
        return SimpleNamespace(text=given)


class Api:
    """Tempo's ``/v1/operations``: the calls received; ``down`` answers 503, ``refused`` 422 (by
    external id, ``*`` for any), ``kept`` a removal Tempo keeps (the user changed it)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.down = False
        self.refused: dict[str, str] = {}
        self.kept: set[str] = set()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == "Bearer token"
        if self.down:
            return httpx2.Response(503)
        body = json.loads(request.content)
        name = request.url.path.removeprefix("/v1/operations/")
        ref = body["external_id"]
        if (reason := self.refused.get(ref) or self.refused.get("*")) is not None:
            return httpx2.Response(422, json={"detail": reason})
        self.calls.append((name, body))
        result: dict[str, Any] = {"outcome": "created"}
        if name == "delete_event":
            result = {"activity": {}, "kept": True} if ref in self.kept else {"deleted": "a1"}
        return httpx2.Response(200, json={"ok": True, "result": result})


class Box:
    """One coachbox: its mailbox, its Gemini, Tempo and its state file."""

    def __init__(self, tmp_path: Path) -> None:
        self.mails: list[Mail] = []
        self.models = Models()
        self.api = Api()
        self.path = tmp_path / "state.json"
        self.notified: list[str] = []
        self.ha_down = False
        self.failure: str | None = None

    def fetch(self, since: date, today: date) -> list[Mail]:
        assert (since, today) == (date(2026, 11, 6), TODAY)
        return self.mails

    def receive(
        self, id_: str, *answers: str | Exception, text: str = "", subject: str = "Plan"
    ) -> None:
        self.mails.append(Mail(id_, TODAY, text, subject))
        self.models.answers += answers

    def http(self) -> httpx2.Client:
        return httpx2.Client(
            base_url="http://tempo",
            headers={"Authorization": "Bearer token"},
            transport=httpx2.MockTransport(self.api),
        )

    def run(self) -> list[tuple[str, dict[str, Any]]]:
        """One pass; the calls Tempo received during it."""
        before = len(self.api.calls)
        with self.http() as http:
            self.failure = run_once(
                self,
                Gemini(SimpleNamespace(models=self.models), "m"),
                Tempo(http),
                self.path,
                TODAY,
                self.notify,
            )
        return self.api.calls[before:]

    def say(self, edit: Callable[[Path, Tempo], Outcome]) -> Outcome:
        """A change made in conversation (Lia, claude.ai): its outcome."""
        with self.http() as http:
            return edit(self.path, Tempo(http))

    def notify(self, message: str) -> None:
        if self.ha_down:
            raise httpx2.ConnectError("down")
        self.notified.append(message)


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


def test_sortie_1h30_is_sent_once_with_its_duration_and_day(box: Box) -> None:
    box.receive(
        "m1@club.be",
        answer(session("Sortie", "2026-11-25", duration_minutes=90)),
        text="Mercredi : Sortie 1h30",
    )
    assert box.run() == [
        ("create_event", element("m1@club.be#1", "Sortie", "2026-11-25", duration_minutes=90))
    ]
    assert box.models.prompts[0].startswith("E-mail date: 2026-11-20 (Friday).")
    assert box.models.prompts[0].endswith("E-mail:\nMercredi : Sortie 1h30")
    assert box.run() == [] and len(box.models.prompts) == 1  # read once, sent once


def test_footing_18h_has_a_suggested_time_and_no_duration(box: Box) -> None:
    box.receive("m1", answer(session("Footing", "2026-11-24", start_time="18:00")))
    # No duration: Tempo keeps the session to confirm.
    assert box.run() == [
        ("create_event", element("m1#1", "Footing", "2026-11-24", suggested_time="18:00"))
    ]


def test_weekly_plan_1h15_in_the_order_of_the_week(box: Box) -> None:
    box.receive(
        "plan",
        answer(
            session("Sortie longue", "2026-11-29", duration_minutes=85),
            session("Test VMA", "2026-11-25", notes="RAC : 10'"),
            session("Endurance", "2026-11-27", duration_minutes=75, notes="1h15'"),
        ),
    )
    assert box.run() == [
        ("create_event", element("plan#2", "Test VMA", "2026-11-25", notes="RAC : 10'")),
        (
            "create_event",
            element(
                "plan#3",
                "Endurance",
                "2026-11-27",
                notes="1h15'",
                duration_minutes=75,
                after=["plan#2"],
            ),
        ),
        (
            "create_event",
            element(
                "plan#1",
                "Sortie longue",
                "2026-11-29",
                duration_minutes=85,
                after=["plan#2", "plan#3"],
            ),
        ),
    ]


def test_ambiguous_fields_stay_empty(box: Box) -> None:
    box.receive(
        "m1",
        answer(session("Footing", "2026-11-25"), session("Fractionné", None)),
        text="Mercredi footing 40' + 20', et un fractionné un de ces jours",
    )
    # Two possible totals: no duration (to confirm); no clear day nor week: not sent.
    assert box.run() == [("create_event", element("m1#1", "Footing", "2026-11-25"))]


def test_a_correction_updates_and_a_cancellation_deletes(box: Box) -> None:
    box.receive(
        "m1",
        answer(
            session("Footing", "2026-11-25", duration_minutes=45),
            session("Fractionné", "2026-11-27", duration_minutes=60),
        ),
    )
    box.run()
    box.receive(
        "m2",
        answer(session("Footing", "2026-11-25", duration_minutes=60, replaces="m1#1")),
        text="Correction : mercredi, 1h et pas 45'",
    )
    assert box.run() == [
        ("create_event", element("m1#1", "Footing", "2026-11-25", duration_minutes=60))
    ]
    assert '"id": "m1#1"' in box.models.prompts[1]  # the sessions already received
    assert '"blocks"' not in box.models.prompts[1]  # Gemini reads what it can write
    box.receive("m3", answer(cancelled=("m1#2",)), text="Pas de fractionné vendredi")
    assert box.run() == [("delete_event", {"source": "coach", "external_id": "m1#2"})]


def test_a_resent_plan_updates_in_place_without_duplicates(box: Box) -> None:
    box.receive(
        "plan",
        answer(
            session("Footing", "2026-11-24", duration_minutes=45),
            session("Test VMA", "2026-11-26"),
            session("Sortie longue", "2026-11-29", duration_minutes=90),
        ),
    )
    box.run()
    box.receive(
        "plan-v2",
        answer(
            session("Footing", "2026-11-24", duration_minutes=45, replaces="plan#1"),  # same
            session("Test VMA", "2026-11-27", replaces="plan#2"),  # moved to Friday
            cancelled=("plan#3",),  # no longer in the plan of the week
        ),
        text="Plan de la semaine, corrigé",
    )
    assert box.run() == [
        ("delete_event", {"source": "coach", "external_id": "plan#3"}),
        ("create_event", element("plan#2", "Test VMA", "2026-11-27", after=["plan#1"])),
    ]
    assert all(f'"id": "plan#{n}"' in box.models.prompts[1] for n in (1, 2, 3))
    assert list(State.load(box.path).sessions) == ["plan#1", "plan#2"]


def test_a_race_is_fixed_at_its_start_else_on_its_day_to_confirm(box: Box) -> None:
    box.receive(
        "m1",
        answer(
            session("Cross", "2026-11-27", kind="race", duration_minutes=40),
            session("Corrida", "2026-11-28", kind="race", start_time="18:30"),
            session("10 km", "2026-11-29", kind="race", start_time="10:00", duration_minutes=45),
        ),
    )
    race = {"source": "coach", "kind": "race", "notes": "", "scheduling": "fixed"}
    assert box.run() == [
        # Without its start or its duration: its day, kept to confirm by Tempo.
        (
            "create_event",
            race
            | {"external_id": "m1#1", "title": "Cross"}
            | {"window_start": "2026-11-27T00:00", "window_end": "2026-11-28T00:00"},
        ),
        (
            "create_event",
            race
            | {"external_id": "m1#2", "title": "Corrida"}
            | {"window_start": "2026-11-28T00:00", "window_end": "2026-11-29T00:00"},
        ),
        (
            "create_event",
            race
            | {"external_id": "m1#3", "title": "10 km"}
            | {"start": "2026-11-29T10:00", "duration_minutes": 45},
        ),
    ]


def test_a_training_without_a_day_is_flexible_in_the_week_stated(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    box.receive(
        "plan",
        answer(
            session("Fractionné", None, week="2026-11-26", start_time="18:00", duration_minutes=60),
            session("Footing", None, week="2026-11-12"),  # a past week
            session("Côtes", None),  # no week either
            session("Cross", None, kind="race", week="2026-11-26"),  # a race needs its day
        ),
        text="Semaine du 23/11 : un fractionné à 18h, le jour que tu veux",
    )
    with caplog.at_level(logging.WARNING):
        # No suggested day, hence no suggested time (Tempo takes one only with a day), nor
        # fixed: its time has no day.
        assert box.run() == [
            ("create_event", element("plan#1", "Fractionné", None, duration_minutes=60))
        ]
    assert [r.getMessage() for r in caplog.records] == [
        "coach session without a clear day (or week), not sent: plan"
    ] * 2


def test_gemini_reads_with_the_instruction_and_the_schema(box: Box) -> None:
    box.receive("m1", answer())
    box.run()
    config = box.models.configs[0]
    assert config.system_instruction == coach.INSTRUCTION
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == Reading.model_json_schema()


@pytest.mark.parametrize(
    "unusable",
    [
        errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE"}}),
        "",  # declined
        answer(session("Footing", "2026-02-30")),  # not a real date
        answer(session("Footing", "2026-11-25", duration_minutes=0)),
        answer(session("Footing", "2026-11-25", replaces="m0#1")),  # never received
    ],
)
def test_without_a_valid_gemini_answer_the_e_mail_waits(box: Box, unusable: Any) -> None:
    box.receive("m1", unusable, answer(session("Footing", "2026-11-25")))
    box.receive("m2", answer(session("Sortie", "2026-11-26")))
    assert box.run() == [] and State.load(box.path).read == []  # m2 is not read before m1
    assert [body["external_id"] for _, body in box.run()] == ["m1#1", "m2#1"]


def test_without_tempo_the_sessions_wait_and_gemini_is_not_asked_again(box: Box) -> None:
    box.receive("m1", answer(session("Footing", "2026-11-25")))
    box.api.down = True
    assert box.run() == []
    box.api.down = False
    assert box.run() == [("create_event", element("m1#1", "Footing", "2026-11-25"))]
    assert len(box.models.prompts) == 1


def test_a_refused_session_is_not_sent_again_nor_followed(box: Box) -> None:
    box.receive(
        "m1",
        answer(session("Footing", "2026-11-24"), session("Sortie", "2026-11-26")),
    )
    box.api.refused["m1#1"] = "fenêtre plus courte que la durée"
    assert box.run() == [("create_event", element("m1#2", "Sortie", "2026-11-26"))]
    assert box.run() == []


def test_a_refused_removal_is_logged_and_not_sent_again(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    box.receive("m1", answer(session("Footing", "2026-11-25")))
    box.run()
    box.api.refused["m1#1"] = "élément terminé"
    box.receive("m2", answer(cancelled=("m1#1",)))
    with caplog.at_level(logging.WARNING):
        assert box.run() == []
    assert "Tempo refused to remove m1#1: élément terminé" in caplog.text
    box.api.refused.clear()
    assert box.run() == [] and State.load(box.path).sent == {}


def test_a_session_whose_day_is_past_is_not_sent(box: Box) -> None:
    box.receive("m1", answer(session("Footing", "2026-11-19"), session("Sortie", "2026-11-20")))
    assert box.run() == [
        (
            "create_event",
            element(
                "m1#2",
                "Sortie",
                "2026-11-20",
                window_start="2026-11-16T00:00",
                window_end="2026-11-23T00:00",
            ),
        )
    ]


def problems(box: Box) -> dict[str, str]:
    return State.load(box.path).problems


def test_an_unread_e_mail_is_a_problem_until_it_is_read(box: Box) -> None:
    box.receive("m1", "", answer(session("Footing", "2026-11-25")), subject="Semaine 48")
    box.run()
    assert problems(box) == {
        "m1": "E-mail du coach du 20/11 « Semaine 48 » : Gemini n'a pas pu le lire. Il sera relu "
        "à la prochaine passe (tant qu'il a moins de 14 jours) ; les e-mails suivants attendent."
    }
    box.run()
    assert problems(box) == {}


def test_a_session_without_a_day_is_a_problem(box: Box) -> None:
    box.receive(
        "m1",
        answer(
            session("Footing", "2026-11-25"),
            session("Côtes", None),
            session("Cross", None, kind="race", week="2026-11-26"),
        ),
    )
    box.run()
    assert problems(box) == {
        "m1#2": "E-mail du coach du 20/11 « Plan » : la séance « Côtes » n'a ni jour ni semaine "
        "claire ; elle n'est pas envoyée au planning.",
        "m1#3": "E-mail du coach du 20/11 « Plan » : la séance « Cross » n'a pas de jour clair ; "
        "elle n'est pas envoyée au planning.",
    }


def test_a_refusal_is_a_problem_until_the_session_is_accepted_or_removed(box: Box) -> None:
    box.receive("m1", answer(session("Footing", "2026-11-24"), session("Sortie", "2026-11-26")))
    box.api.refused["m1#1"] = "fenêtre plus courte que la durée"
    box.api.refused["m1#2"] = "élément verrouillé"
    box.run()
    assert problems(box) == {
        "m1#1": "Séance du coach « Footing » (24/11) : le planning l'a refusée "
        "(fenêtre plus courte que la durée).",
        "m1#2": "Séance du coach « Sortie » (26/11) : le planning l'a refusée "
        "(élément verrouillé).",
    }
    box.api.refused.clear()
    box.receive(
        "m2",
        answer(session("Footing", "2026-11-25", replaces="m1#1"), cancelled=("m1#2",)),
    )
    box.run()
    assert problems(box) == {}


def test_a_refused_removal_is_a_problem(box: Box) -> None:
    box.receive("m1", answer(session("Footing", "2026-11-25")))
    box.run()
    box.api.refused["m1#1"] = "élément terminé"
    box.receive("m2", answer(cancelled=("m1#1",)))
    box.run()
    assert problems(box) == {
        "m1#1": "Séance du coach « Footing » : le planning a refusé de la retirer "
        "(élément terminé)."
    }


def test_a_refused_change_keeps_the_former_version(box: Box) -> None:
    box.receive("m1", answer(session("Footing", "2026-11-24")))
    box.run()
    box.api.refused["m1#1"] = "élément verrouillé"
    box.receive("m2", answer(session("Footing", "2026-11-25", replaces="m1#1")))
    box.run()
    assert problems(box) == {
        "m1#1": "Séance du coach « Footing » (25/11) : le planning a refusé sa modification "
        "(élément verrouillé) ; il garde la version d'avant."
    }


def test_a_refused_session_whose_day_is_past_is_no_longer_a_problem(box: Box) -> None:
    box.receive("m1", answer(session("Footing", "2026-11-24")))
    box.api.refused["m1#1"] = "fenêtre trop courte"
    box.run()
    assert list(problems(box)) == ["m1#1"]
    state = State.load(box.path)
    with httpx2.Client(base_url="http://tempo", transport=httpx2.MockTransport(box.api)) as http:
        deliver(state, Tempo(http), date(2026, 11, 25), lambda: state.save(box.path))
    assert problems(box) == {}


def test_a_pass_says_what_kept_it_from_going_through(box: Box) -> None:
    box.receive("m1", "", answer(session("Footing", "2026-11-25")))
    box.run()
    assert box.failure == "Gemini n'a pas pu lire un e-mail du coach."
    box.api.down = True
    box.run()
    assert box.failure == "Le planning est injoignable (Tempo: HTTP 503)."
    box.api.down = False
    box.run()
    assert box.failure is None


def test_each_problem_is_notified_once_and_again_with_a_new_reason(box: Box) -> None:
    box.receive("m1", answer(session("Footing", "2026-11-24")))
    box.api.refused["m1#1"] = "fenêtre trop courte"
    box.ha_down = True
    box.run()
    assert box.notified == []  # Home Assistant down: retried at the next pass
    box.ha_down = False
    box.run()
    box.run()
    assert box.notified == [problems(box)["m1#1"]]
    box.api.refused["m1#1"] = "élément verrouillé"
    box.receive("m2", answer(session("Footing", "2026-11-25", replaces="m1#1")))
    box.run()
    assert len(box.notified) == 2 and "élément verrouillé" in box.notified[1]
    box.api.refused.clear()
    box.receive("m3", answer(session("Footing", "2026-11-26", replaces="m1#1")))
    box.run()
    assert State.load(box.path).notified == {}


def test_home_assistant_s_notifier_receives_the_problem() -> None:
    received: list[tuple[str, dict[str, Any]]] = []

    def ha(request: httpx2.Request) -> httpx2.Response:
        received.append((request.url.path, json.loads(request.content)))
        return httpx2.Response(200, json=[])

    with httpx2.Client(base_url="http://ha", transport=httpx2.MockTransport(ha)) as http:
        Notifier(http)("Séance refusée")
    assert received == [
        (
            "/api/services/script/notifier",
            {
                "title": "coachbox",
                "message": "Séance refusée",
                "sujet": "coach",
                "urgence": "important",
            },
        )
    ]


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
    assert box.notified == []  # already told in the conversation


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
    """The README's conversion of the state for coachbox 0.5.0, which sends a session's notes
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
    readme = Path(__file__).parents[1].joinpath("README.md").read_text(encoding="utf-8")
    match = re.search(r"jq '([^']+)' state\.json > state\.0\.5\.json", readme)
    assert match is not None
    converted = subprocess.run(  # noqa: S603 - the README's own filter, on a test state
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
