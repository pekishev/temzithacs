"""Platform for climate integration."""
from __future__ import annotations

import logging

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import callback

from .const import (
    DOMAIN,
    HVAC_TO_MODE,
    OPERATION_MODES,
    PRESET_FAST_HEAT,
    PRESET_HEAT,
    PRESET_HEATER_ONLY,
    PRESET_TO_MODE,
)
from .coordinator import TemzitUpdateCoordinator
from .entity import TemzitEntity, temzit_update

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass,
    entry,
    async_add_entities,
) -> None:
    """Add climate entity for the heat pump."""

    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            TemzitClimate(coordinator),
        ]
    )


class TemzitClimate(TemzitEntity, ClimateEntity):
    """House heating and cooling. One settings byte holds the operating mode."""

    _attr_name = "Обогрев дома"
    _attr_translation_key = "heating"
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.PRESET_MODE
    )
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL]
    _attr_hvac_mode = HVACMode.OFF
    _attr_preset_modes = [PRESET_HEAT, PRESET_FAST_HEAT, PRESET_HEATER_ONLY]
    _attr_preset_mode = None
    _attr_is_aux_heat = False
    _attr_min_temp = 5.0
    _attr_max_temp = 50.0
    _attr_target_temperature_step = 1.0

    def __init__(self, coordinator: TemzitUpdateCoordinator):
        """Pass coordinator to CoordinatorEntity."""
        super().__init__(coordinator)
        self._attr_unique_id = coordinator.config_entry.entry_id + "_climate"

    def _apply_operation(self) -> None:
        """Show the configured mode, and the live action separately."""
        running = self.coordinator.data.state
        settings = self.coordinator.settings
        configured = settings.mode if settings is not None else None
        if configured in OPERATION_MODES:
            hvac_name, preset = OPERATION_MODES[configured]
            self._attr_hvac_mode = HVACMode(hvac_name)
            self._attr_preset_mode = preset
        else:
            self._attr_preset_mode = None
            if running == 5:
                self._attr_hvac_mode = HVACMode.COOL
            elif running == 0:
                self._attr_hvac_mode = HVACMode.OFF
            else:
                self._attr_hvac_mode = HVACMode.HEAT
        self._attr_hvac_action = _hvac_action(running, configured)

    @callback
    @temzit_update
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if self.coordinator.data is None:
            self.async_write_ha_state()
            return
        self._attr_current_temperature = self.coordinator.data.return_temp
        self._attr_target_temperature = self.coordinator.data.target_water_temp
        self._attr_is_aux_heat = self.coordinator.data.main_heater_is_on
        self._apply_operation()
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs) -> None:
        """Set new target temperature."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return

        try:
            await self.coordinator.client.set_target_temperature(temperature)
            await self.coordinator.async_request_refresh()
        except Exception as err:
            _LOGGER.error("Error setting temperature: %s", err)
            raise

    async def async_set_hvac_mode(self, hvac_mode: HVACMode | str) -> None:
        """Set stop, heat or cool. Heat variants are presets."""
        if isinstance(hvac_mode, HVACMode):
            mode_name = hvac_mode.value
        elif isinstance(hvac_mode, str):
            mode_name = hvac_mode.lower()
        else:
            raise ValueError(f"Unsupported HVAC mode: {hvac_mode!r}")

        if mode_name not in HVAC_TO_MODE:
            raise ValueError(
                f"HVAC mode {hvac_mode} is not supported. "
                f"Supported modes: {self._attr_hvac_modes}"
            )

        try:
            await self.coordinator.client.set_operation_mode(HVAC_TO_MODE[mode_name])
            await self.coordinator.async_request_refresh()
        except Exception as err:
            _LOGGER.error("Error setting HVAC mode: %s", err)
            raise

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set normal heat, fast heat or heater-only."""
        if preset_mode not in PRESET_TO_MODE:
            raise ValueError(
                f"Preset {preset_mode} is not supported. "
                f"Supported presets: {self._attr_preset_modes}"
            )
        try:
            await self.coordinator.client.set_operation_mode(PRESET_TO_MODE[preset_mode])
            await self.coordinator.async_request_refresh()
        except Exception as err:
            _LOGGER.error("Error setting preset mode: %s", err)
            raise


def _hvac_action(running: int, configured: int | None) -> HVACAction:
    """Map the live state word to a climate action."""
    if running == 5:
        return HVACAction.COOLING
    if 1 <= running <= 4:
        return HVACAction.HEATING
    if running == 0 and configured not in (None, 0):
        return HVACAction.IDLE
    if running == 0:
        return HVACAction.OFF
    return HVACAction.IDLE
