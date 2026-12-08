"""Shared fixtures for coachbox tests (coachbox's HTTP API is always mocked)."""

from __future__ import annotations

import pytest
from homeassistant.const import CONF_API_TOKEN, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.coachbox.const import DOMAIN

BASE = "http://coachbox:8000"
PROBLEMS = f"{BASE}/v1/problems"
TOKEN = "super-secret-token"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Enable loading custom integrations in all tests."""


@pytest.fixture(autouse=True)
async def core_components(hass: HomeAssistant) -> None:
    """Set up the core component (always loaded in a real instance)."""
    assert await async_setup_component(hass, "homeassistant", {})


@pytest.fixture
def mock_config_entry() -> MockConfigEntry:
    """Return a coachbox config entry."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="coachbox",
        unique_id=BASE,
        data={CONF_URL: BASE, CONF_API_TOKEN: TOKEN, CONF_VERIFY_SSL: True},
    )
