"""Home Assistant's notification gateway: a service, ``script.notifier`` by default
(``COACHBOX_HA_NOTIFY_SERVICE``), called by its REST API (``POST /api/services/<domain>/
<service>``, long-lived access token)."""

import httpx2


class Notifier:
    def __init__(self, http: httpx2.Client, service: str) -> None:
        """``http``: a client with Home Assistant's base URL and the ``Authorization`` header;
        ``service``: ``<domain>.<service>``, which takes the fields ``title``, ``message``,
        ``sujet`` and ``urgence``."""
        self._http = http
        self._url = "/api/services/" + service.replace(".", "/", 1)

    def __call__(self, message: str) -> None:
        """Send one problem to the user (raises ``httpx2.HTTPError`` when it was not sent)."""
        body = {
            "title": "coachbox",
            "message": message,
            "sujet": "coach",
            "urgence": "important",
        }
        self._http.post(self._url, json=body).raise_for_status()
