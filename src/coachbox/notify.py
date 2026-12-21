"""Home Assistant's notifications: each phone of ``COACHBOX_HA_NOTIFY_PHONES`` (its
``notify.mobile_app_<device>`` service, which the Companion App creates), called by Home
Assistant's REST API (``POST /api/services/notify/<service>``, long-lived access token) in the
Companion App's format."""

import hashlib

import httpx2

GROUP = "coach"
"""The subject of coachbox's notifications: their group on the phones."""


def tag(ref: str) -> str:
    """The identity of the problem ``ref`` on the phones: a new reason replaces its
    notification, its end clears it. Short (iOS keeps at most 64 bytes) and without the
    problem's id, which may be an e-mail's Message-ID."""
    return "coachbox-" + hashlib.sha256(ref.encode()).hexdigest()[:16]


class Notifier:
    def __init__(self, http: httpx2.Client, phones: list[str], title: str) -> None:
        """``http``: a client with Home Assistant's base URL and the ``Authorization`` header;
        ``phones``: their services, ``notify.mobile_app_<device>``; ``title``: the title of
        each notification."""
        self._http = http
        self._urls = ["/api/services/" + phone.replace(".", "/", 1) for phone in phones]
        self._title = title

    def __call__(self, message: str, tag: str, url: str | None) -> None:
        """Send a problem to each phone, ``active``: it asks for the user's action. ``url``: a
        Home Assistant page the notification opens (``url`` on iOS, ``clickAction`` on
        Android)."""
        data = {"group": GROUP, "tag": tag, "push": {"interruption-level": "active"}}
        if url is not None:
            data |= {"url": url, "clickAction": url}
        self._send({"title": self._title, "message": message, "data": data})

    def clear(self, tag: str) -> None:
        """Remove the notification ``tag`` from each phone: its problem is gone."""
        self._send({"message": "clear_notification", "data": {"tag": tag}})

    def _send(self, body: dict[str, object]) -> None:
        """To each phone, even after one failed; raises the first ``httpx2.HTTPError`` then."""
        failed: httpx2.HTTPError | None = None
        for url in self._urls:
            try:
                self._http.post(url, json=body).raise_for_status()
            except httpx2.HTTPError as exc:
                failed = failed or exc
        if failed is not None:
            raise failed
