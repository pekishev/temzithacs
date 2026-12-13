"""Select platform for the compressor power limit."""
from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.core import callback

from .const import COMPRESSOR_POWER_LIMIT_OPTIONS, DOMAIN
from .entity import TemzitEntity, temzit_update

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Set up the compressor power limit select."""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([CompressorPowerLimitSelect(coordinator)])


class CompressorPowerLimitSelect(TemzitEntity, SelectEntity):
    """Show the active limit and change the main configuration limit."""

    _attr_name = "Ограничение мощности компрессора"
    _attr_translation_key = "compressor_power_limit"
    _attr_icon = "mdi:speedometer"
    _attr_options = list(COMPRESSOR_POWER_LIMIT_OPTIONS)

    def __init__(self, coordinator) -> None:
        """Pass coordinator to CoordinatorEntity."""
        super().__init__(coordinator)
        self._attr_unique_id = (
            coordinator.config_entry.entry_id + "_compressor_power_limit"
        )
        self._apply_limit()

    @property
    def available(self) -> bool:
        """Unavailable without a recognized active limit from the state poll."""
        state = self.coordinator.data
        return (
            super().available
            and state is not None
            and 0 <= state.compressor_limit_index < len(COMPRESSOR_POWER_LIMIT_OPTIONS)
        )

    def _apply_limit(self) -> None:
        """Copy the KKBlimit index into the select option."""
        state = self.coordinator.data
        if state is None:
            self._attr_current_option = None
            return
        index = state.compressor_limit_index
        if 0 <= index < len(COMPRESSOR_POWER_LIMIT_OPTIONS):
            self._attr_current_option = COMPRESSOR_POWER_LIMIT_OPTIONS[index]
            return
        _LOGGER.debug("Unknown compressor limit index %s", index)
        self._attr_current_option = None

    @callback
    @temzit_update
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        self._apply_limit()
        self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        """Set the compressor power limit."""
        try:
            index = COMPRESSOR_POWER_LIMIT_OPTIONS.index(option)
        except ValueError as err:
            raise ValueError(f"Unsupported compressor power limit: {option}") from err

        try:
            await self.coordinator.client.set_compressor_power_limit(index)
            await self.coordinator.async_request_refresh()
        except Exception as err:
            _LOGGER.error("Error setting compressor power limit: %s", err)
            raise
