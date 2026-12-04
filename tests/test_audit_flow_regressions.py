"""Regressions from the v1.9.13 audit; all controller traffic is mocked."""

from unittest.mock import AsyncMock, patch

import aiohttp
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType

from custom_components.blinds_control import DOMAIN
from custom_components.blinds_control.nice_protocol import NiceController

from .conftest import BASE_URL, MockConfigEntry
from .http_mock import MockHTTP


def make_entry():
    """Return a configured controller with one selected motor."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Nice Controller",
        unique_id="nice_controller_audit",
        data={
            "http_base_url": BASE_URL,
            "http_username": "user",
            "http_password": "pass",
            "http_timeout": 10,
            "move_time": 30,
            "devices": [
                {"id": "1,01", "name": "MBA 3", "module": "m", "adr": "1", "ept": "01"}
            ],
            "groups": [],
        },
    )


async def test_loaded_options_refresh_reports_failed_reload(
    hass, device_list_xml, group_list_xml
):
    """A rejected reload must not end the refresh flow with success."""
    entry = make_entry()
    entry.add_to_hass(hass)

    with MockHTTP() as mock_http:
        mock_http.get(f"{BASE_URL}/cgi/devlst.xml", body=device_list_xml, repeat=True)
        mock_http.get(f"{BASE_URL}/cgi/grplst.xml", body=group_list_xml, repeat=True)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        try:
            with patch.object(
                hass.config_entries, "async_reload", new=AsyncMock(return_value=False)
            ) as reload_entry:
                result = await hass.config_entries.options.async_init(entry.entry_id)
                result = await hass.config_entries.options.async_configure(
                    result["flow_id"], {"action": "refresh"}
                )
                result = await hass.config_entries.options.async_configure(
                    result["flow_id"], {"confirm_refresh": True}
                )
                await hass.async_block_till_done()
            reload_entry.assert_awaited_once_with(entry.entry_id)
            assert result["type"] is FlowResultType.FORM
            assert result["errors"] == {"base": "refresh_failed"}
        finally:
            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()


async def test_failed_first_refresh_closes_controller_session(hass):
    """A failed first fetch must not leave its unregistered HTTP client open."""
    entry = make_entry()
    entry.add_to_hass(hass)
    created_clients = []
    initialize = NiceController._ensure_initialized

    async def track_initialized_session(controller):
        await initialize(controller)
        assert controller._http_session is not None
        created_clients.append((controller, controller._http_session))

    try:
        with MockHTTP() as mock_http, patch.object(
            NiceController, "_ensure_initialized", new=track_initialized_session
        ):
            mock_http.get(
                f"{BASE_URL}/cgi/devlst.xml",
                exception=aiohttp.ClientConnectionError("mock controller offline"),
            )
            await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            mock_http.assert_called_once()
        assert created_clients
        assert all(session.closed for _, session in created_clients)
    finally:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        for controller, _ in created_clients:
            await controller.cleanup()
