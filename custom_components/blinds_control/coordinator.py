"""Status polling for the Nice controller."""
from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .nice_protocol import NiceController

_LOGGER = logging.getLogger(__name__)


class NiceStatusCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Coordinator for polling Nice controller device states."""

    def __init__(
        self,
        hass: HomeAssistant,
        controller: NiceController,
        config_entry: ConfigEntry | None = None,
    ) -> None:
        """Initialize the coordinator."""
        entry_kwargs = {} if config_entry is None else {"config_entry": config_entry}
        super().__init__(
            hass,
            _LOGGER,
            name="Nice Blinds Controller status",
            update_interval=timedelta(seconds=10),
            **entry_kwargs,
        )
        self._controller = controller

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        """Fetch latest device data from controller."""
        try:
            return await self._controller.get_all_device_status()
        except Exception as err:
            raise UpdateFailed(f"Failed to refresh device status: {err}") from err
