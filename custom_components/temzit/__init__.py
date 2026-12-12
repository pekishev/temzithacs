"""Custom integration to integrate temzit with Home Assistant.

For more details about this integration, please refer to
https://github.com/pekishev/temzithacs
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_IP_ADDRESS, Platform
from homeassistant.core import HomeAssistant

from .api import TemzitApiClient
from .const import CONF_FLOW_COEFFICIENT, DEFAULT_FLOW_COEFFICIENT, DOMAIN
from .coordinator import TemzitUpdateCoordinator

# Load platforms with this module (import executor), not later in the event loop.
from . import climate, select, sensor, water_heater  # noqa: F401

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.CLIMATE,
    Platform.WATER_HEATER,
    Platform.SELECT,
]


# https://developers.home-assistant.io/docs/config_entries_index/#setting-up-an-entry
async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up this integration using UI."""
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator = TemzitUpdateCoordinator(
        hass=hass,
        client=TemzitApiClient(
            ip=entry.data[CONF_IP_ADDRESS],
            flow_coefficient=float(
                entry.options.get(CONF_FLOW_COEFFICIENT, DEFAULT_FLOW_COEFFICIENT)
            ),
        ),
    )
    # https://developers.home-assistant.io/docs/integration_fetching_data#coordinated-single-api-poll-for-data-for-all-entities
    await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Handle removal of an entry."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)
    return unloaded


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry."""
    await async_unload_entry(hass, entry)
    await async_setup_entry(hass, entry)
