"""DataUpdateCoordinator for Temzit integration."""
from __future__ import annotations

from datetime import timedelta
import asyncio

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.exceptions import ConfigEntryAuthFailed

from .api import (
    TemzitApiClient,
    TemzitApiClientAuthenticationError,
    TemzitApiClientError,
)
from .const import DOMAIN, LOGGER


# https://developers.home-assistant.io/docs/integration_fetching_data#coordinated-single-api-poll-for-data-for-all-entities
class TemzitUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from the API."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        client: TemzitApiClient,
    ) -> None:
        """Initialize."""
        self.client = client
        self.settings = None
        super().__init__(
            hass=hass,
            logger=LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=30),
        )

    async def _async_update_data(self):
        """Update data via library."""
        try:
            # Note: asyncio.TimeoutError and aiohttp.ClientError are already
            # handled by the data update coordinator.
            async with asyncio.timeout(30):
                # The controller accepts one TCP session at a time. A settings
                # request sent immediately after a state request is dropped, so
                # the compressor-limit select never receives its packet.
                # Settings first, then a pause, then state: that order answers both.
                try:
                    self.settings = await self.client.fetch_settings()
                except TemzitApiClientError as settings_error:
                    LOGGER.debug(
                        "Temzit settings poll failed, keeping the previous settings: %s",
                        settings_error,
                    )
                await asyncio.sleep(2)
                return await self.client.fetch_data()
        except TemzitApiClientAuthenticationError as exception:
            raise ConfigEntryAuthFailed(exception) from exception
        except TemzitApiClientError as exception:
            # Device is often powered off. Do not keep the last payload:
            # entities become unavailable instead of showing stale readings.
            LOGGER.debug("Temzit poll failed: %s", exception)
            return None
