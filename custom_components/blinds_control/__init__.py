"""The Blinds Control integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .arbiter import CommandArbiter
from .coordinator import NiceStatusCoordinator
from .nice_protocol import NiceController

DOMAIN = "blinds_control"
PLATFORMS: list[Platform] = [Platform.COVER]


async def _async_shutdown(
    arbiter: CommandArbiter, coordinator: NiceStatusCoordinator, controller: NiceController
) -> None:
    """Cancel pending work, stop polling, then close the HTTP session."""
    await arbiter.async_close()
    await coordinator.async_shutdown()
    await controller.cleanup()


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Blinds Control from a config entry."""
    controller = NiceController(
        http_config={
            "base_url": entry.data.get("http_base_url"),
            "username": entry.data.get("http_username"),
            "password": entry.data.get("http_password"),
            "timeout": entry.data.get("http_timeout", 10),
        }
    )
    coordinator = NiceStatusCoordinator(hass, controller, entry)
    arbiter = CommandArbiter(controller)

    try:
        # Raises ConfigEntryNotReady while the controller is unreachable, so
        # Home Assistant retries the entry.
        await coordinator.async_config_entry_first_refresh()
        await arbiter.async_prime(
            [group["num"] for group in entry.data.get("groups", []) if group.get("num")]
        )

        controller_device = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, entry.entry_id)},
            name="Nice Controller",
            manufacturer="Nice S.p.A.",
            model="IT4WiFi / MyNice",
            configuration_url=entry.data.get("http_base_url"),
        )
        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
            "config": dict(entry.data),
            "controller_device_id": controller_device.id,
            "controller": controller,
            "coordinator": coordinator,
            "arbiter": arbiter,
        }
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        # Includes cancellation: nothing else owns these yet.
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        await _async_shutdown(arbiter, coordinator, controller)
        raise

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        runtime = hass.data[DOMAIN].pop(entry.entry_id)
        await _async_shutdown(runtime["arbiter"], runtime["coordinator"], runtime["controller"])

    return unload_ok
