"""Home Assistant's notification gateway: ``script.notifier`` called by its REST API
(``POST /api/services/script/notifier``, long-lived access token)."""

import httpx2

SCRIPT = "/api/services/script/notifier"


class Notifier:
    def __init__(self, http: httpx2.Client) -> None:
        """``http``: a client with Home Assistant's base URL and the ``Authorization`` header."""
        self._http = http

    def __call__(self, message: str) -> None:
        """Send one problem to the user (raises ``httpx2.HTTPError`` when it was not sent)."""
        body = {
            "title": "coachbox",
            "message": message,
            "sujet": "coach",
            "urgence": "important",
        }
        self._http.post(SCRIPT, json=body).raise_for_status()
