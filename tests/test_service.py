"""A pass with simulated Gemini answers and a simulated Tempo API: what Tempo receives."""

import json
import logging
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
from coachbox.service import State, deliver, run_once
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
    """Tempo's ``/v1/operations``: the calls received; ``down`` answers 503, ``refused`` 422."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.down = False
        self.refused: dict[str, str] = {}

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == "Bearer token"
        if self.down:
            return httpx2.Response(503)
        body = json.loads(request.content)
        name = request.url.path.removeprefix("/v1/operations/")
        if (reason := self.refused.get(body["external_id"])) is not None:
            return httpx2.Response(422, json={"detail": reason})
        self.calls.append((name, body))
        return httpx2.Response(200, json={"ok": True, "result": {"outcome": "created"}})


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

    def run(self) -> list[tuple[str, dict[str, Any]]]:
        """One pass; the calls Tempo received during it."""
        before = len(self.api.calls)
        http = httpx2.Client(
            base_url="http://tempo",
            headers={"Authorization": "Bearer token"},
            transport=httpx2.MockTransport(self.api),
        )
        with http:
            self.failure = run_once(
                self,
                Gemini(SimpleNamespace(models=self.models), "m"),
                Tempo(http),
                self.path,
                TODAY,
                self.notify,
            )
        return self.api.calls[before:]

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
            session("Fractionné", None, week="2026-11-26", start_time="18:00"),
            session("Footing", None, week="2026-11-12"),  # a past week
            session("Côtes", None),  # no week either
            session("Cross", None, kind="race", week="2026-11-26"),  # a race needs its day
        ),
        text="Semaine du 23/11 : un fractionné à 18h, le jour que tu veux",
    )
    with caplog.at_level(logging.WARNING):
        # No suggested day, hence no suggested time (Tempo takes one only with a day).
        assert box.run() == [("create_event", element("plan#1", "Fractionné", None))]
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
