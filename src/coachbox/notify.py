"""Home Assistant's notifications: a ``notify.*`` service (``COACHBOX_HA_NOTIFY_SERVICE``, e.g. a
phone's ``notify.mobile_app_*`` or a notification intermediary), called by its REST API (``POST
/api/services/notify/<service>``, long-lived access token) in the format of the Home Assistant
Companion App."""

import httpx2

SUBJECT = "coach"
"""coachbox's subject: the group of its notifications and their tag, so that a new problem
replaces the last one shown."""


class Notifier:
    def __init__(self, http: httpx2.Client, service: str, title: str) -> None:
        """``http``: a client with Home Assistant's base URL and the ``Authorization`` header;
        ``service``: ``notify.<service>``; ``title``: the title of each notification."""
        self._http = http
        self._url = "/api/services/" + service.replace(".", "/", 1)
        self._title = title

    def __call__(self, message: str) -> None:
        """Send one problem to the user, at the level ``active`` (with a sound); quieting it at
        night is the intermediary's rule. Raises ``httpx2.HTTPError`` when it was not sent."""
        body = {
            "title": self._title,
            "message": message,
            "data": {
                "group": SUBJECT,
                "tag": SUBJECT,
                "push": {"interruption-level": "active"},
            },
        }
        self._http.post(self._url, json=body).raise_for_status()
