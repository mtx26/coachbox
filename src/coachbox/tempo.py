"""Tempo's API (``POST /v1/operations/<name>``, bearer token): the elements of the source
``coach`` are written by ``create_event`` (same source and external id: updated in place),
removed by ``delete_event``, and read by ``list_activities`` filtered by that source, where
Tempo placed them (Tempo#42)."""

from datetime import date, datetime, tzinfo
from typing import Any

import httpx2

from coachbox.coach import SOURCE, CoachDays


class TempoUnavailableError(Exception):
    """Tempo did not answer (network, error status): retried at the next pass."""


class NotAllowedError(TempoUnavailableError):
    """Tempo refused the call to coachbox's token (403): a write waits for the next pass, as
    when Tempo is unavailable."""


class RefusedError(Exception):
    """Tempo refused the element (422) with its reason: sending it again would not help."""


class Tempo:
    def __init__(self, http: httpx2.Client, days: CoachDays) -> None:
        """``http``: a client with Tempo's base URL and the ``Authorization`` header; ``days``:
        how the coach's days are sent (``COACHBOX_COACH_DAYS``)."""
        self._http = http
        self.days = days

    def create(self, element: dict[str, Any]) -> str:
        """Write the element; returns Tempo's ``outcome`` (created, updated, unchanged,
        proposed)."""
        return str(self._call("create_event", element).get("outcome"))

    def delete(self, ref: str) -> str:
        """Remove the element; returns what Tempo did: ``deleted``, ``kept`` (the user changed
        it: Tempo keeps it and tells them) or ``absent``."""
        result = self._call("delete_event", {"source": SOURCE, "external_id": ref})
        return "kept" if result.get("kept") else str(result.get("outcome", "deleted"))

    def placed(self, tz: tzinfo) -> dict[str, date]:
        """The day Tempo placed each of its elements on, by external id (``placements``, in
        Tempo's timezone ``tz``): one call, done and missed elements included (where they were
        done). Before Tempo#42, Tempo refuses the source (``RefusedError``) or the read
        (``NotAllowedError``)."""
        result = self._call("list_activities", {"source": SOURCE, "include_inactive": True})
        return placements(result, tz)

    def _call(self, name: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._http.post(f"/v1/operations/{name}", json=body)
        except httpx2.HTTPError as exc:
            raise TempoUnavailableError(f"Tempo: {type(exc).__name__}") from exc
        if response.status_code == 422:  # refused: {"detail": "<reason>"}
            raise RefusedError(str(response.json().get("detail")))
        if response.status_code == 403:
            raise NotAllowedError("Tempo: HTTP 403")
        if response.status_code != 200:
            raise TempoUnavailableError(f"Tempo: HTTP {response.status_code}")
        result: dict[str, Any] = response.json()["result"]
        return result


def placements(result: dict[str, Any], tz: tzinfo) -> dict[str, date]:
    """``list_activities``' answer (Tempo#42: ``activity_out`` with ``external_id``) as the day
    each element of the source ``coach`` is placed on: the day in ``tz`` of its planned start
    (a fixed one: its own start), else of its first session in the plan (done or missed). An
    element without either (not placed yet) is left out. The one place that reads that
    answer."""
    days: dict[str, date] = {}
    for activity in result.get("activities", []):
        ref = activity.get("external_id")
        starts = [activity.get("planned_start")]
        starts += [session.get("start") for session in activity.get("sessions", [])]
        start = next((start for start in starts if start), None)
        if ref is None or start is None or activity.get("source", SOURCE) != SOURCE:
            continue
        moment = datetime.fromisoformat(start)  # without offset: Tempo's local time
        days[ref] = (moment.astimezone(tz) if moment.tzinfo else moment).date()
    return days
