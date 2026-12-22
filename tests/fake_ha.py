"""Home Assistant 2026.12's REST API with the Garmin Connect integration 3.1.3, simulated: ``GET
/api/config``, the integration's workout services (``POST /api/services/garmin_connect/
<service>``) and its sensor « Last activities » (``GET /api/states/<entity>``), answered as Home
Assistant answers them (``services.py`` and ``sensor.py`` of the integration, ``components/api``
of Home Assistant), each service call kept. No network, no Home Assistant, no Garmin.

- A service Home Assistant does not have, or data its schema refuses: 400, plain text.
- A ``ServiceValidationError`` (no account, integration not loaded): 400, ``{"message": …}``.
- A ``HomeAssistantError`` (Garmin failed, refused the tokens, or has no such id): 500,
  ``{"message": "Failed to <verb> workout: <Garmin's error>"}``.
"""

import itertools
import json
from collections.abc import Callable
from datetime import date
from typing import Any

import httpx2

URL = "http://homeassistant:8123"
TOKEN = "ha-token"
DOMAIN = "garmin_connect"
ACTIVITIES = "sensor.garmin_connect_last_activities"

_NOT_FOUND = {
    "create_workout": "POST failed: 404",
    "update_workout": "PUT failed: 404",
    "delete_workout": "DELETE failed: 404",
    "schedule_workout": "POST failed: 404",
    "unschedule_workout": "DELETE failed: 404",
}


def _positive(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _day(value: Any) -> bool:
    try:
        date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return True


# Each service's schema: its fields and their check, all required but create's date; any
# other field is refused.
_FIELDS: dict[str, dict[str, Callable[[Any], bool]]] = {
    "create_workout": {"workout": lambda w: isinstance(w, dict), "date": _day},
    "update_workout": {"workout_id": _positive, "workout": lambda w: isinstance(w, dict)},
    "delete_workout": {"workout_id": _positive},
    "schedule_workout": {"workout_id": _positive, "date": _day},
    "unschedule_workout": {"schedule_id": _positive},
}
_ANSWERS = {"create_workout", "schedule_workout"}  # SupportsResponse.OPTIONAL; the others NONE


class FakeHomeAssistant:
    """``loaded`` false: no garmin_connect integration loaded (no account added); ``down``:
    unreachable; ``invalid``: Home Assistant's own validation message to every service call
    (400), e.g. the integration not loaded; ``relogin``: Garmin refuses the integration's
    tokens; ``failing``: those services fail on Garmin's side. ``workouts`` and ``schedules``:
    Garmin's library and calendar; ``activities``: the latest activities, as the sensor « Last
    activities » lists them (None: no such sensor)."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.loaded = True
        self.down = False
        self.invalid: str | None = None
        self.relogin = False
        self.failing: set[str] = set()
        self.workouts: dict[int, dict[str, Any]] = {}
        self.schedules: dict[int, int] = {}
        """Calendar entry id: its workout id."""
        self.activities: list[dict[str, Any]] | None = []
        self.timeouts: set[float] = set()
        """How long the service calls wait for their answer (read timeout, in seconds)."""
        self._ids = itertools.count(101)

    def client(self) -> httpx2.Client:
        """As coachbox's: Home Assistant's URL and coachbox's long-lived access token."""
        return httpx2.Client(
            base_url=URL,
            headers={"Authorization": f"Bearer {TOKEN}"},
            transport=httpx2.MockTransport(self),
        )

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if self.down:
            raise httpx2.ConnectError("down", request=request)
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if (request.method, request.url.path) == ("GET", "/api/config"):
            loaded = [DOMAIN, f"{DOMAIN}.sensor", f"{DOMAIN}.calendar"] if self.loaded else []
            return httpx2.Response(200, json={"components": ["api", "script", *loaded]})
        if request.method == "GET":
            absent = not self.loaded or self.activities is None
            if request.url.path != f"/api/states/{ACTIVITIES}" or absent:
                return self._message(404, "Entity not found.")
            attributes = {"last_activities": self.activities, "friendly_name": "Last activities"}
            return httpx2.Response(
                200, json={"entity_id": ACTIVITIES, "state": "0", "attributes": attributes}
            )
        assert request.method == "POST"
        self.timeouts.add(request.extensions["timeout"]["read"])
        domain, _, service = request.url.path.removeprefix("/api/services/").partition("/")
        data = json.loads(request.content)
        fields = _FIELDS.get(service, {})
        required = set(fields) - ({"date"} if service == "create_workout" else set())
        valid = required <= set(data) <= set(fields)
        if domain != DOMAIN or not self.loaded or not fields or not valid:
            return httpx2.Response(400, text="400: Bad Request")  # ServiceNotFound, vol.Invalid
        if not all(fields[name](value) for name, value in data.items()):
            return httpx2.Response(400, text="400: Bad Request")
        answer = "return_response" in request.url.params
        if answer and service not in _ANSWERS:
            return self._message(400, "Service does not support responses.")
        if self.invalid is not None:
            return self._message(400, self.invalid)
        verb = service.removesuffix("_workout")
        if self.relogin:
            return self._message(
                500,
                f"Failed to {verb} workout: Session expired, re-login required: refresh "
                "token refused",
            )
        if service in self.failing:
            return self._message(500, f"Failed to {verb} workout: POST failed: 503")
        result = getattr(self, service)(**data)
        if result is None:
            return self._message(500, f"Failed to {verb} workout: {_NOT_FOUND[service]}")
        return httpx2.Response(
            200,
            json={"changed_states": [], "service_response": result} if answer else [],
        )

    @staticmethod
    def _message(status: int, message: str) -> httpx2.Response:
        return httpx2.Response(status, json={"message": message})

    def create_workout(self, workout: dict[str, Any]) -> dict[str, Any]:
        workout_id = next(self._ids)
        self.workouts[workout_id] = workout
        self.calls.append(("create", workout["workoutName"]))
        return {"workout_id": workout_id}

    def update_workout(self, workout_id: int, workout: dict[str, Any]) -> dict[str, Any] | None:
        if workout_id not in self.workouts:
            return None
        self.workouts[workout_id] = workout
        self.calls.append(("update", workout_id, workout["workoutName"]))
        return {}

    def delete_workout(self, workout_id: int) -> dict[str, Any] | None:
        """Its calendar entries go with it."""
        if self.workouts.pop(workout_id, None) is None:
            return None
        self.schedules = {s: w for s, w in self.schedules.items() if w != workout_id}
        self.calls.append(("delete", workout_id))
        return {}

    def schedule_workout(self, workout_id: int, date: str) -> dict[str, Any] | None:
        if workout_id not in self.workouts:
            return None
        schedule_id = next(self._ids)
        self.schedules[schedule_id] = workout_id
        self.calls.append(("schedule", workout_id, date))
        return {"schedule_id": schedule_id, "workout_id": workout_id, "date": date}

    def unschedule_workout(self, schedule_id: int) -> dict[str, Any] | None:
        if self.schedules.pop(schedule_id, None) is None:
            return None
        self.calls.append(("unschedule", schedule_id))
        return {}
