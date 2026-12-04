"""Tests for the config and options flows."""
from unittest.mock import patch

import aiohttp
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType

from custom_components.blinds_control import DOMAIN

from .conftest import BASE_URL, MockConfigEntry
from .http_mock import MockHTTP


async def _start_connection(hass):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )


async def test_full_flow_creates_entry(hass, device_list_xml, group_list_xml):
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=200, body=device_list_xml)
        m.get(f"{BASE_URL}/cgi/grplst.xml", status=200, body=group_list_xml)

        result = await _start_connection(hass)
        assert result["step_id"] == "http_connection"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "http_base_url": BASE_URL,
                "http_username": "user",
                "http_password": "pass",
                "http_timeout": 10,
            },
        )
        assert result["step_id"] == "select_devices"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"devices": ["1,01", "1,0F"], "move_time": 25},
        )
        assert result["step_id"] == "review_groups"

        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"use_groups": True}
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert data["move_time"] == 25
    assert {d["id"] for d in data["devices"]} == {"1,01", "1,0F"}
    assert [g["num"] for g in data["groups"]] == ["1", "3"]


async def test_reject_groups_creates_entry_without_them(
    hass, device_list_xml, group_list_xml
):
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=200, body=device_list_xml)
        m.get(f"{BASE_URL}/cgi/grplst.xml", status=200, body=group_list_xml)

        result = await _start_connection(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "http_base_url": BASE_URL,
                "http_username": "user",
                "http_password": "pass",
                "http_timeout": 10,
            },
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"devices": ["1,01"], "move_time": 30}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"use_groups": False}
        )

    assert result["type"] == FlowResultType.CREATE_ENTRY
    assert result["data"]["groups"] == []


async def test_invalid_url(hass):
    result = await _start_connection(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "http_base_url": "192.168.1.1",  # no scheme
            "http_username": "user",
            "http_password": "pass",
            "http_timeout": 10,
        },
    )
    assert result["type"] == FlowResultType.FORM
    assert result["errors"] == {"http_base_url": "invalid_url"}


async def test_invalid_auth(hass):
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=401)
        result = await _start_connection(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "http_base_url": BASE_URL,
                "http_username": "user",
                "http_password": "bad",
                "http_timeout": 10,
            },
        )
    assert result["errors"] == {"base": "invalid_auth"}


async def test_cannot_connect(hass):
    with MockHTTP() as m:
        m.get(
            f"{BASE_URL}/cgi/devlst.xml",
            exception=aiohttp.ClientConnectionError("no route"),
        )
        result = await _start_connection(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "http_base_url": BASE_URL,
                "http_username": "user",
                "http_password": "pass",
                "http_timeout": 10,
            },
        )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_no_devices_found(hass, empty_device_list_xml):
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=200, body=empty_device_list_xml)
        result = await _start_connection(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "http_base_url": BASE_URL,
                "http_username": "user",
                "http_password": "pass",
                "http_timeout": 10,
            },
        )
    assert result["errors"] == {"base": "no_devices_found"}


def _options_entry(**kwargs):
    return MockConfigEntry(
        domain=DOMAIN,
        title="Nice Controller",
        unique_id="nice_controller_test",
        data={
            "http_base_url": BASE_URL,
            "http_username": "user",
            "http_password": "pass",
            "http_timeout": 10,
            "move_time": 30,
            "devices": [{"id": "1,01", "name": "MBA 3", "module": "m", "adr": "1", "ept": "01"}],
            "groups": [],
        },
        **kwargs,
    )


async def test_options_refresh_updates_entry(hass, device_list_xml, group_list_xml):
    entry = _options_entry()
    entry.add_to_hass(hass)

    with MockHTTP() as m:
        # Needed by the refresh itself and by the reload's coordinator refresh.
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=200, body=device_list_xml, repeat=True)
        m.get(f"{BASE_URL}/cgi/grplst.xml", status=200, body=group_list_xml, repeat=True)

        result = await hass.config_entries.options.async_init(entry.entry_id)
        assert result["step_id"] == "main_menu"

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"action": "refresh"}
        )
        assert result["step_id"] == "refresh_devices"

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"confirm_refresh": True}
        )
        await hass.async_block_till_done()

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert {d["id"] for d in entry.data["devices"]} == {"1,01", "1,0F", "10,05"}
        assert [g["num"] for g in entry.data["groups"]] == ["1", "3"]

        # The refresh loaded the entry; unload it so its HTTP session closes.
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_loaded_options_refresh_reloads_once_and_replaces_runtime(
    hass, device_list_xml, group_list_xml
):
    entry = _options_entry(options={"kept": "yes"})
    entry.add_to_hass(hass)

    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=200, body=device_list_xml, repeat=True)
        m.get(f"{BASE_URL}/cgi/grplst.xml", status=200, body=group_list_xml, repeat=True)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        old_runtime = hass.data[DOMAIN][entry.entry_id]
        assert hass.states.get("cover.office_3") is None

        reload_entry = hass.config_entries.async_reload
        with patch.object(hass.config_entries, "async_reload", wraps=reload_entry) as reloaded:
            result = await hass.config_entries.options.async_init(entry.entry_id)
            result = await hass.config_entries.options.async_configure(
                result["flow_id"], {"action": "refresh"}
            )
            result = await hass.config_entries.options.async_configure(
                result["flow_id"], {"confirm_refresh": True}
            )
            await hass.async_block_till_done()

        assert result["type"] is FlowResultType.CREATE_ENTRY
        reloaded.assert_awaited_once_with(entry.entry_id)
        assert entry.state is ConfigEntryState.LOADED
        assert entry.options == {"kept": "yes"}
        assert hass.states.get("cover.office_3") is not None
        assert hass.states.get("cover.office_group_office") is not None

        # The old runtime is gone: closed controller, closed arbiter, new objects in place.
        new_runtime = hass.data[DOMAIN][entry.entry_id]
        assert new_runtime["controller"] is not old_runtime["controller"]
        assert old_runtime["controller"]._http_session is None
        assert old_runtime["arbiter"].closed
        assert not new_runtime["arbiter"].closed

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def test_options_done_preserves_existing_options(hass):
    entry = _options_entry(options={"kept": "yes"})
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"action": "done"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"kept": "yes"}
