"""Tempo's API (``POST /v1/operations/<name>``) for coachbox's token, simulated: the elements it
writes (``create_event``, ``delete_event``) and, through ``list_activities`` filtered by its
source, where Tempo placed them: refused (422) as today, until Tempo#42 lets a service read its
own elements. No network, no Tempo."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2

URL = "http://tempo"
TOKEN = "token"
BEFORE_42 = "arguments invalides : source: Extra inputs are not permitted"
"""Tempo's answer to ``list_activities`` with ``source`` before Tempo#42."""


class FakeTempo:
    """The calls that write, received (``calls``); ``down`` answers 503, ``refused`` 422 (by
    external id, ``*`` for any), ``kept`` a removal Tempo keeps (the user changed it).
    ``activities``: what ``list_activities`` gives (``activity``); None: refused as before
    Tempo#42; ``forbidden``: refused to coachbox's token (403). ``reads``: the
    ``list_activities`` calls."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.down = False
        self.refused: dict[str, str] = {}
        self.kept: set[str] = set()
        self.activities: list[dict[str, Any]] | None = None
        self.forbidden = False
        self.reads = 0

    def client(self) -> httpx2.Client:
        """As coachbox's: Tempo's URL and coachbox's token."""
        return httpx2.Client(
            base_url=URL,
            headers={"Authorization": f"Bearer {TOKEN}"},
            transport=httpx2.MockTransport(self),
        )

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if self.down:
            return httpx2.Response(503)
        body = json.loads(request.content)
        name = request.url.path.removeprefix("/v1/operations/")
        if name == "list_activities":
            return self._list(body)
        ref = body["external_id"]
        if (reason := self.refused.get(ref) or self.refused.get("*")) is not None:
            return httpx2.Response(422, json={"detail": reason})
        self.calls.append((name, body))
        result: dict[str, Any] = {"outcome": "created"}
        if name == "delete_event":
            result = {"activity": {}, "kept": True} if ref in self.kept else {"deleted": "a1"}
        return httpx2.Response(200, json={"ok": True, "result": result})

    def _list(self, body: dict[str, Any]) -> httpx2.Response:
        self.reads += 1
        assert body == {"source": "coach", "include_inactive": True}
        if self.forbidden:
            return httpx2.Response(403, json={"detail": "token not allowed for this source"})
        if self.activities is None:
            return httpx2.Response(422, json={"detail": BEFORE_42})
        own = [a for a in self.activities if a["source"] == body["source"]]  # Tempo#42's filter
        return httpx2.Response(200, json={"ok": True, "result": {"activities": own}})


def activity(
    ref: str,
    *starts: datetime,
    scheduling: str = "flexible",
    state: str = "planned",
    source: str = "coach",
) -> dict[str, Any]:
    """An element as ``list_activities`` gives it (``activity_out`` with ``external_id``,
    Tempo#42): its sessions in the plan at ``starts``, in ``state``; its ``planned_start``, its
    first planned session's (a fixed element: its own start)."""
    planned = [s for s in starts if state == "planned" or scheduling == "fixed"]
    return {
        "id": "a1",
        "kind": "training",
        "title": "Séance",
        "scheduling": scheduling,
        "status": "active" if state == "planned" else state,
        "planned_start": planned[0].isoformat() if planned else None,
        "sessions": [
            {
                "block_id": "b1",
                "start": start.isoformat(),
                "end": (start + timedelta(hours=1)).isoformat(),
                "state": state,
                "locked": False,
            }
            for start in starts
        ],
        "source": source,
        "external_id": ref,
    }


def utc(text: str) -> datetime:
    """An instant as Tempo writes it (``2026-11-26T17:00`` UTC)."""
    return datetime.fromisoformat(text).replace(tzinfo=UTC)
