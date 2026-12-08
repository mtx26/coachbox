"""Notifications of the problems coachbox lists (coachbox mocked)."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.coachbox import TITLE, notification_id
from custom_components.coachbox.const import SCAN_INTERVAL

from .conftest import PROBLEMS

NO_DAY = "E-mail du coach du 20/11 « Plan » : la séance « Côtes » n'a ni jour ni semaine claire."
REFUSED = "Séance du coach « Footing » (24/11) : le planning l'a refusée (élément verrouillé)."


def shown(hass: HomeAssistant) -> dict[str, Any]:
    return dict(persistent_notification._async_get_or_create_notifications(hass))


async def answer(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    freezer: FrozenDateTimeFactory,
    **problems: str,
) -> None:
    """coachbox now lists ``problems``; the next poll."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(PROBLEMS, json={"problems": problems})
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def test_each_problem_is_notified_once_then_dismissed_when_solved(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    aioclient_mock.get(PROBLEMS, json={"problems": {"<m1>#2": NO_DAY}})
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    notification = shown(hass)[notification_id("<m1>#2")]
    assert (notification["title"], notification["message"]) == (TITLE, NO_DAY)

    persistent_notification.async_dismiss(hass, notification_id("<m1>#2"))  # read by the user
    await answer(hass, aioclient_mock, freezer, **{"<m1>#2": NO_DAY, "m2#1": REFUSED})
    assert list(shown(hass)) == [notification_id("m2#1")]  # the dismissed one stays dismissed

    persistent_notification.async_dismiss(hass, notification_id("m2#1"))
    again = REFUSED.replace("élément verrouillé", "fenêtre trop courte")  # changed, refused again
    await answer(hass, aioclient_mock, freezer, **{"<m1>#2": NO_DAY, "m2#1": again})
    assert shown(hass)[notification_id("m2#1")]["message"] == again

    await answer(hass, aioclient_mock, freezer, **{"<m1>#2": NO_DAY})  # m2#1 accepted since
    assert shown(hass) == {}


async def test_a_restart_does_not_notify_again(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    aioclient_mock.get(PROBLEMS, json={"problems": {"m2#1": REFUSED}})
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    persistent_notification.async_dismiss(hass, notification_id("m2#1"))
    freezer.tick(5)  # the store is saved
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert shown(hass) == {}


async def test_coachbox_unreachable_or_refusing_the_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, mock_config_entry: MockConfigEntry
) -> None:
    aioclient_mock.get(PROBLEMS, status=503)
    mock_config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY

    aioclient_mock.clear_requests()
    aioclient_mock.get(PROBLEMS, status=401)
    await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert mock_config_entry.state is ConfigEntryState.SETUP_ERROR
    assert [flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()] == [
        "reauth"
    ]
