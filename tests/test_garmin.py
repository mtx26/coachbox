"""Garmin: a structured session as a Garmin workout (a mapping onto python-garminconnect's
typed models), the day it is scheduled on, a pass bringing the Garmin calendar up to date
with a simulated account (created, unchanged, changed, removed, past, Garmin down, login
needed, no account), the account's login and the login command run by hand."""

import logging
from datetime import date
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fake_garmin import FakeGarmin
from garminconnect import GarminConnectAuthenticationError

from coachbox import garmin
from coachbox.garmin import LOGIN, Account, LoginNeededError, Scheduled, Sync, workout
from coachbox.service import State
from coachbox.session import Session

TODAY = date(2026, 11, 20)  # a Friday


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


def test_garmin_gets_the_session_s_own_day_until_tempo_says_where_it_placed_it() -> None:
    assert garmin.day(session(start_time="18:00", duration_minutes=45)) == date(2026, 11, 26)
    assert garmin.day(session()) == date(2026, 11, 26)  # flexible: its suggested day
    assert garmin.day(session(day=None, week="2026-11-23")) is None  # no day: not sent


class Pass:
    """Passes over one state with a simulated Garmin account."""

    def __init__(self, tmp_path: Path) -> None:
        self.account = FakeGarmin()
        self.sync = Sync(self.account)
        self.path = tmp_path / "state.json"
        self.state = State()

    def run(self, today: date = TODAY) -> list[tuple[Any, ...]]:
        """One pass; the calls Garmin received during it."""
        before = len(self.account.calls)
        self.sync(self.state, today, lambda: self.state.save(self.path))
        assert State.load(self.path).garmin == self.state.garmin  # saved as it goes
        return self.account.calls[before:]


@pytest.fixture
def passes(tmp_path: Path) -> Pass:
    passes = Pass(tmp_path)
    passes.state.save(passes.path)
    return passes


def test_a_session_becomes_a_workout_scheduled_on_its_day_then_sent_to_the_watch(
    passes: Pass,
) -> None:
    passes.state.sessions = {
        "s1": INTERVALS,
        "s2": session("Footing", day=None, week="2026-11-23"),  # no day yet (Tempo#42)
    }
    assert passes.run() == [("upload", "Fractionné"), ("schedule", 101, "2026-11-26"), ("send",)]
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
    assert passes.run() == []  # unchanged: nothing sent, Garmin not even asked
    assert passes.account.logins == [True]


def test_a_changed_session_updates_its_workout_and_moves_it(passes: Pass) -> None:
    passes.state.sessions = {"s1": INTERVALS}
    passes.run()
    passes.state.sessions["s1"] = INTERVALS.model_copy(update={"title": "Fractionné court"})
    assert passes.run() == [("update", 101, "Fractionné court"), ("send",)]  # same workout
    passes.state.sessions["s1"] = INTERVALS.model_copy(update={"day": date(2026, 11, 27)})
    assert passes.run() == [
        ("update", 101, "Fractionné"),
        ("reschedule", 102, "2026-11-27"),
        ("send",),
    ]
    assert passes.state.garmin["s1"].day == date(2026, 11, 27)
    assert passes.state.garmin["s1"].workout == workout(INTERVALS).to_dict()


def test_a_removed_session_is_unscheduled_and_its_workout_deleted(passes: Pass) -> None:
    passes.state.sessions = {"s1": INTERVALS, "s2": session("Footing", "2026-11-24")}
    passes.run()
    del passes.state.sessions["s1"]
    passes.state.sessions["s2"] = session("Footing", day=None, week="2026-11-23")  # no day
    # By the order they were sent in: the Footing first (its day was earlier).
    assert passes.run() == [
        ("unschedule", 102),
        ("delete", 101),
        ("unschedule", 104),
        ("delete", 103),
    ]
    assert passes.state.garmin == {}


def test_a_past_session_is_not_sent_nor_changed(passes: Pass) -> None:
    passes.state.sessions = {"s0": session("Footing", "2026-11-19"), "s1": INTERVALS}
    assert passes.run() == [("upload", "Fractionné"), ("schedule", 101, "2026-11-26"), ("send",)]
    passes.state.sessions["s1"] = INTERVALS.model_copy(update={"notes": "Sur route."})
    assert passes.run(today=date(2026, 11, 27)) == []  # its day is past: left as it was
    assert passes.run(today=date(2026, 11, 26)) == [("update", 101, "Fractionné"), ("send",)]


def test_garmin_down_is_said_then_everything_waits_for_the_next_pass(passes: Pass) -> None:
    passes.state.sessions = {"s1": INTERVALS}
    passes.account.down = True
    assert passes.run() == []
    status = passes.sync.status
    assert status is not None and status.synced is None and status.error_at is not None
    assert status.error == (
        "Garmin est injoignable (ConnectionError) : nouvel essai à la prochaine passe."
    )
    assert passes.state.garmin == {} and passes.state.problems == {}  # not notified
    passes.account.down = False
    assert passes.run() == [("upload", "Fractionné"), ("schedule", 101, "2026-11-26"), ("send",)]
    assert status.synced is not None and status.synced > status.error_at  # the error is past


def test_a_failure_half_way_is_never_a_duplicate(passes: Pass) -> None:
    passes.state.sessions = {"s1": INTERVALS, "s2": session("Footing", "2026-11-27")}
    passes.account.failing = {"schedule"}
    # Nothing new on the calendar: nothing sent to the watch.
    assert passes.run() == [("upload", "Fractionné"), ("upload", "Footing")]
    status = passes.sync.status
    assert status is not None and status.error == (
        "Envoi d'une séance à Garmin impossible (ConnectionError) : nouvel essai à la prochaine "
        "passe ; la séance est dans le journal."
    )
    assert passes.state.garmin["s1"].schedule_id is None  # the workout is kept, not uploaded again
    passes.account.failing = set()
    assert passes.run() == [
        ("schedule", 101, "2026-11-26"),
        ("schedule", 102, "2026-11-27"),
        ("send",),
    ]


def test_a_failed_removal_or_send_to_the_watch_is_said_and_the_removal_tried_again(
    passes: Pass,
) -> None:
    passes.state.sessions = {"s1": INTERVALS}
    passes.account.failing = {"send"}
    passes.run()
    status = passes.sync.status
    assert status is not None and status.error == (
        "Envoi des entraînements à la montre impossible (ConnectionError) ; ils sont dans le "
        "calendrier Garmin."
    )
    del passes.state.sessions["s1"]
    passes.account.failing = {"delete"}
    assert passes.run() == [("unschedule", 102)]
    assert status.error == (
        "Retrait d'une séance de Garmin impossible (ConnectionError) : nouvel essai à la "
        "prochaine passe ; la séance est dans le journal."
    )
    assert "s1" in passes.state.garmin  # kept until Garmin removes it
    passes.account.failing = set()
    assert passes.run() == [("delete", 101)]  # already unscheduled: Garmin's 404 is done
    assert passes.state.garmin == {}


def test_a_login_by_hand_is_asked_once_and_never_tried_alone_again(passes: Pass) -> None:
    """No one can type an MFA code in a pass, and a refused password must not be tried every
    30 minutes: while the login is to be done by hand, only the tokens are tried."""
    passes.state.sessions = {"s1": INTERVALS}
    passes.account.refused = True
    assert passes.run() == []
    assert passes.state.problems == {"garmin": LOGIN}
    status = passes.sync.status
    assert status is not None and status.error == LOGIN
    passes.run()
    assert passes.account.logins == [True, False]
    passes.account.refused = False  # garmin-login run by hand: new tokens
    assert passes.run() == [("upload", "Fractionné"), ("schedule", 101, "2026-11-26"), ("send",)]
    assert passes.account.logins == [True, False, False] and passes.state.problems == {}
    passes.state.sessions["s1"] = INTERVALS.model_copy(update={"notes": ""})
    passes.run()
    assert passes.account.logins[-1] is True  # by itself again


def test_without_secrets_nor_tokens_nothing_is_sent_and_it_is_said_once(
    passes: Pass, caplog: pytest.LogCaptureFixture
) -> None:
    passes.state.sessions = {"s1": INTERVALS}
    passes.account.linked = False
    with caplog.at_level(logging.INFO):
        passes.run()
        passes.run()
    assert passes.account.logins == [] and passes.sync.status is None
    assert [r.getMessage() for r in caplog.records] == [
        "Garmin: no account (secrets coachbox_garmin_email and coachbox_garmin_password, or "
        "tokens from garmin-login): nothing sent"
    ]


class Client:
    """python-garminconnect's ``Garmin``, simulated: an MFA code asked at login, its tokens
    written (``.client.dump``). ``refused``: the login raises the library's error."""

    made: ClassVar[list["Client"]] = []
    refused: ClassVar[bool] = False

    def __init__(
        self, email: str | None = None, password: str | None = None, prompt_mfa: Any = None
    ) -> None:
        self.email, self.password, self.prompt_mfa = email, password, prompt_mfa
        self.code: str | None = None
        self.tokenstore: str | None = None
        self.client = self
        Client.made.append(self)

    def login(self, tokenstore: str | None = None) -> tuple[None, None]:
        self.tokenstore = tokenstore
        if Client.refused:
            raise GarminConnectAuthenticationError("MFA Required but no prompt_mfa")
        if self.prompt_mfa is not None:
            self.code = self.prompt_mfa()
        return None, None

    def dump(self, path: str) -> None:
        Path(path).mkdir(mode=0o700, exist_ok=True)
        Path(path, "garmin_tokens.json").write_text("{}", encoding="utf-8")


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> type[Client]:
    monkeypatch.setattr(garmin, "Garmin", Client)
    monkeypatch.setattr(Client, "made", [])
    monkeypatch.setattr(Client, "refused", False)
    return Client


def test_the_login_by_hand_asks_the_mfa_code_and_keeps_only_the_tokens(
    client: type[Client], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tokens = tmp_path / "garmin"
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return "123456"

    garmin.login(Account(tokens, "runner@example.org", "s3cret"), ask, ask)
    (made,) = client.made
    assert (made.email, made.password, made.code) == ("runner@example.org", "s3cret", "123456")
    assert asked == ["Code MFA Garmin : "]  # e-mail and password from the secrets
    assert made.tokenstore == str(tokens) and (tokens / "garmin_tokens.json").exists()
    assert "s3cret" not in capsys.readouterr().out
    assert Account(tokens).configured()  # the passes now use the tokens


def test_without_secrets_the_login_by_hand_asks_the_e_mail_and_password(
    client: type[Client], tmp_path: Path
) -> None:
    answers = {"Adresse e-mail Garmin : ": "runner@example.org", "Code MFA Garmin : ": "1"}
    hidden: list[str] = []

    def secret(prompt: str) -> str:
        hidden.append(prompt)
        return "typed"

    garmin.login(Account(tmp_path / "garmin"), answers.__getitem__, secret)
    assert hidden == ["Mot de passe Garmin : "]  # never echoed
    assert (client.made[0].email, client.made[0].password) == ("runner@example.org", "typed")


def test_a_refused_login_by_hand_says_so(client: type[Client], tmp_path: Path) -> None:
    client.refused = True
    with pytest.raises(SystemExit, match="GarminConnectAuthenticationError"):
        garmin.login(Account(tmp_path / "garmin", "runner@example.org", "s3cret"), str, str)
    assert not (tmp_path / "garmin").exists()


def test_the_account_uses_its_secrets_only_when_asked(client: type[Client], tmp_path: Path) -> None:
    account = Account(tmp_path / "garmin", "runner@example.org", "s3cret")
    assert account.configured() and not Account(tmp_path / "garmin").configured()
    account.connect(credentials=True)
    account.connect(credentials=False)  # the tokens alone
    assert [(c.email, c.password, c.prompt_mfa) for c in client.made] == [
        ("runner@example.org", "s3cret", None),  # no one to type an MFA code
        (None, None, None),
    ]
    assert {c.tokenstore for c in client.made} == {str(tmp_path / "garmin")}
    client.refused = True
    with pytest.raises(LoginNeededError):
        account.connect(credentials=True)
