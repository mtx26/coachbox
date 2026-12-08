"""coachbox integration for Home Assistant: a notification when the coach's plan is not imported.

coachbox (its own service) reads the coach's e-mails and sends the sessions to the planning.
What did not reach it (an e-mail Gemini could not read, a session without a clear day, a
session the planning refused) is listed by coachbox with the reason, in French
(``GET /v1/problems``). Each new problem becomes one persistent notification; a problem that
coachbox no longer lists (the e-mail was read later, the session accepted) dismisses its
notification. The problems already notified are stored with their message, so a dismissed
notification does not come back after a restart, and a new reason for the same problem is
notified again.
"""

from __future__ import annotations

import hashlib
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_TOKEN, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import CoachboxApiClient, CoachboxAuthError, CoachboxError
from .const import DOMAIN, LOGGER, SCAN_INTERVAL

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
TITLE = "coachbox : plan du coach non importé"

type CoachboxConfigEntry = ConfigEntry[DataUpdateCoordinator[dict[str, str]]]


def client_for(hass: HomeAssistant, url: str, token: str, verify_ssl: bool) -> CoachboxApiClient:
    """A client of coachbox on Home Assistant's shared session."""
    return CoachboxApiClient(async_get_clientsession(hass, verify_ssl=verify_ssl), url, token)


def notification_id(problem: str) -> str:
    """The notification of a problem (its id holds the e-mail's Message-ID)."""
    return f"{DOMAIN}_{hashlib.sha256(problem.encode()).hexdigest()[:16]}"


async def async_setup_entry(hass: HomeAssistant, entry: CoachboxConfigEntry) -> bool:
    """Poll coachbox's problems and notify the new ones."""
    client = client_for(
        hass,
        entry.data[CONF_URL],
        entry.data[CONF_API_TOKEN],
        entry.data.get(CONF_VERIFY_SSL, True),
    )
    store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")
    # Each problem notified, with its message: a new reason for the same one is notified again.
    notified: dict[str, str] = dict((await store.async_load() or {}).get("notified", {}))

    async def update() -> dict[str, str]:
        try:
            return await client.problems()
        except CoachboxAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except CoachboxError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err

    coordinator: DataUpdateCoordinator[dict[str, str]] = DataUpdateCoordinator(
        hass,
        LOGGER,
        config_entry=entry,
        name=DOMAIN,
        update_method=update,
        update_interval=SCAN_INTERVAL,
    )

    @callback
    def notify() -> None:
        if not coordinator.last_update_success:
            return
        problems = coordinator.data
        for problem, message in problems.items():
            if notified.get(problem) != message:
                persistent_notification.async_create(
                    hass, message, title=TITLE, notification_id=notification_id(problem)
                )
        for problem in notified.keys() - problems.keys():
            persistent_notification.async_dismiss(hass, notification_id(problem))
        if notified != problems:
            notified.clear()
            notified.update(problems)
            store.async_delay_save(lambda: {"notified": notified}, 1)

    await coordinator.async_config_entry_first_refresh()
    entry.async_on_unload(coordinator.async_add_listener(notify))
    notify()
    entry.runtime_data = coordinator
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CoachboxConfigEntry) -> bool:
    """Unload a config entry (the listener is removed with it)."""
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Forget the problems already notified."""
    await Store[dict[str, Any]](hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()
