"""Tempo's API (``POST /v1/operations/<name>``, bearer token): the elements of the source
``coach`` are written by ``create_event`` (same source and external id: updated in place) and
removed by ``delete_event``."""

from typing import Any

import httpx2

from coachbox.coach import SOURCE


class TempoUnavailableError(Exception):
    """Tempo did not answer (network, error status): retried at the next pass."""


class RefusedError(Exception):
    """Tempo refused the element (422) with its reason: sending it again would not help."""


class Tempo:
    def __init__(self, http: httpx2.Client) -> None:
        """``http``: a client with Tempo's base URL and the ``Authorization`` header."""
        self._http = http

    def create(self, element: dict[str, Any]) -> str:
        """Write the element; returns Tempo's ``outcome`` (created, updated, unchanged,
        proposed)."""
        return str(self._call("create_event", element).get("outcome"))

    def delete(self, ref: str) -> None:
        self._call("delete_event", {"source": SOURCE, "external_id": ref})

    def _call(self, name: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._http.post(f"/v1/operations/{name}", json=body)
        except httpx2.HTTPError as exc:
            raise TempoUnavailableError(f"Tempo: {type(exc).__name__}") from exc
        if response.status_code == 422:  # refused: {"detail": "<reason>"}
            raise RefusedError(str(response.json().get("detail")))
        if response.status_code != 200:
            raise TempoUnavailableError(f"Tempo: HTTP {response.status_code}")
        result: dict[str, Any] = response.json()["result"]
        return result
