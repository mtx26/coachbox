"""The Garmin account, simulated: what coachbox calls on it (python-garminconnect's methods,
same names and arguments), each call kept. No network, no Garmin account."""

import itertools
from typing import Any

import requests
from garminconnect import GarminConnectNotFoundError
from garminconnect.workout import RunningWorkout

from coachbox.garmin import LoginNeededError


class FakeGarmin:
    """``configured`` and ``connect`` as ``garmin.Account``, then the library's calls.

    ``down``: Garmin unreachable at login; ``failing``: the calls of that name fail;
    ``refused``: the tokens are refused and no unattended login works (MFA, password);
    ``linked`` false: no secrets nor tokens."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.logins: list[bool] = []
        self.down = False
        self.failing: set[str] = set()
        self.refused = False
        self.linked = True
        self._ids = itertools.count(101)

    def configured(self) -> bool:
        return self.linked

    def connect(self, credentials: bool) -> "FakeGarmin":
        self.logins.append(credentials)
        if self.down:
            raise requests.ConnectionError("down")
        if self.refused:
            raise LoginNeededError
        return self

    def _call(self, *call: Any) -> int:
        if call[0] in self.failing:
            raise requests.ConnectionError("down")
        self.calls.append(call)
        return next(self._ids)

    def upload_running_workout(self, workout: Any) -> dict[str, Any]:
        assert isinstance(workout, RunningWorkout)
        return {"workoutId": self._call("upload", workout.workoutName)}

    def update_workout(
        self, workout_id: int | str, workout_json: dict[str, Any] | str
    ) -> dict[str, Any]:
        assert isinstance(workout_json, dict)
        self._call("update", workout_id, workout_json["workoutName"])
        return {}

    def delete_workout(self, workout_id: int | str) -> Any:
        self._call("delete", workout_id)

    def schedule_workout(self, workout_id: int | str, date_str: str) -> dict[str, Any]:
        return {"workoutScheduleId": self._call("schedule", workout_id, date_str)}

    def reschedule_workout(self, scheduled_workout_id: int | str, cdate: str) -> Any:
        self._call("reschedule", scheduled_workout_id, cdate)

    def unschedule_workout(self, scheduled_workout_id: int | str) -> Any:
        if ("unschedule", scheduled_workout_id) in self.calls:  # already gone: Garmin's 404
            raise GarminConnectNotFoundError("API Error 404")
        self._call("unschedule", scheduled_workout_id)

    def send_scheduled_workouts_to_devices(self) -> Any:
        self._call("send")
