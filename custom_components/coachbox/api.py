"""Thin asynchronous client for coachbox's HTTP API (``GET /v1/problems``)."""

from __future__ import annotations

from typing import Any

import aiohttp
from yarl import URL

from .const import TIMEOUT_SECONDS


class CoachboxError(Exception):
    """coachbox could not be reached or gave an unexpected answer."""


class CoachboxAuthError(CoachboxError):
    """The token was rejected (HTTP 401/403)."""


def normalize_url(url: str) -> str:
    """Return a canonical base URL (lower-case scheme/host, no trailing slash)."""
    parsed = URL(url.strip())
    if not parsed.scheme or not parsed.host or parsed.scheme not in ("http", "https"):
        raise ValueError("invalid url")
    path = parsed.path.rstrip("/")
    port = f":{parsed.explicit_port}" if parsed.explicit_port is not None else ""
    return f"{parsed.scheme.lower()}://{parsed.host.lower()}{port}{path}"


class CoachboxApiClient:
    """Client for coachbox, with Home Assistant's bearer token."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str, token: str) -> None:
        """Initialize the client with an existing aiohttp session."""
        self._session = session
        self._url = f"{normalize_url(base_url)}/v1/problems"
        self._token = token

    async def problems(self) -> dict[str, str]:
        """What the coach sent that did not reach the planning: id -> why, in French."""
        try:
            async with self._session.get(
                self._url,
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
            ) as response:
                if response.status in (401, 403):
                    raise CoachboxAuthError("token rejected")
                if response.status != 200:
                    raise CoachboxError(f"HTTP {response.status}")
                body: Any = await response.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise CoachboxError(str(err) or type(err).__name__) from err
        problems = body.get("problems") if isinstance(body, dict) else None
        if not isinstance(problems, dict):
            raise CoachboxError("unexpected answer")
        return {str(key): str(message) for key, message in problems.items()}
