"""Tests for entry setup, unload and service dispatch through Home Assistant."""
import asyncio
from datetime import timedelta
from unittest.mock import patch

import aiohttp
import pytest
import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.blinds_control import DOMAIN, cover as cover_module
from custom_components.blinds_control.nice_protocol import NiceController

from .conftest import BASE_URL, MockConfigEntry, async_fire_time_changed
from .fakes import SleepControl, finished
from .http_mock import MockHTTP, normalize_url

DEVLST = f"{BASE_URL}/cgi/devlst.xml"
GRPITM = f"{BASE_URL}/cgi/grpitm.xml?num=1"
OK = "<nice><result>0</result></nice>"

BLIND = "cover.mba_3"
UNKNOWN_POSITION_BLIND = "cover.sunroom_1"
GROUP = "cover.office_group_office"


def devcmd(ept, cmd, adr="1"):
    return f"{BASE_URL}/cgi/devcmd.xml?adr={adr}&ept={ept}&cmd={cmd}"


def grpcmd(dat):
    return f"{BASE_URL}/cgi/grpcmd.xml?req=R&num=1&dat={dat}"


def requested(mock_http, fragment):
    return [str(url) for (_method, url) in mock_http.requests if fragment in str(url)]


def was_requested(mock_http, url):
    return ("GET", normalize_url(url)) in mock_http.requests


def integration_tasks():
    return [task for task in asyncio.all_tasks() if task.get_name().startswith("blinds_control")]


def make_entry():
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
            "devices": [
                {"id": "1,01", "name": "MBA 3", "module": "Era Mat MA (1,1)", "adr": "1", "ept": "01"},
                {"id": "1,0F", "name": "Office 3", "module": "Era Mat MA (1,15)", "adr": "1", "ept": "0F"},
                {"id": "10,05", "name": "Sunroom 1", "module": "Era Mat MA (10,5)", "adr": "10", "ept": "05"},
            ],
            "groups": [{"num": "1", "name": "Office", "enabled": "1"}],
        },
    )


@pytest.fixture
def sessions():
    """Every HTTP session a NiceController opens during the test."""
    created = []
    initialize = NiceController._ensure_initialized

    async def track(controller):
        await initialize(controller)
        if controller._http_session not in created:
            created.append(controller._http_session)

    with patch.object(NiceController, "_ensure_initialized", new=track):
        yield created


@pytest.fixture
async def loaded(hass, sessions, device_list_xml, group_item_xml):
    """A loaded entry; yields (entry, mock_http) and unloads afterwards."""
    entry = make_entry()
    entry.add_to_hass(hass)
    with MockHTTP() as mock_http:
        mock_http.get(DEVLST, body=device_list_xml, repeat=True)
        mock_http.get(GRPITM, body=group_item_xml, repeat=True)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        yield entry, mock_http
        if entry.state is ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
    assert all(session.closed for session in sessions)
    assert integration_tasks() == []


async def test_offline_at_startup_retries_then_loads(
    hass, sessions, device_list_xml, group_item_xml, caplog
):
    entry = make_entry()
    entry.add_to_hass(hass)
    with MockHTTP() as mock_http:
        mock_http.get(DEVLST, exception=aiohttp.ClientConnectionError("mock controller offline"))
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert len(sessions) == 1 and sessions[0].closed
        assert hass.states.async_all("cover") == []
        assert "before calling async_forward_entry_setups" not in caplog.text

        mock_http.get(DEVLST, body=device_list_xml, repeat=True)
        mock_http.get(GRPITM, body=group_item_xml, repeat=True)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=5))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.state is ConfigEntryState.LOADED
        assert hass.states.get(BLIND).state == "closed"
        assert len(sessions) == 2 and not sessions[1].closed

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    assert all(session.closed for session in sessions)


async def test_forwarding_failure_closes_session(hass, sessions, device_list_xml, group_item_xml):
    entry = make_entry()
    entry.add_to_hass(hass)
    with MockHTTP() as mock_http, patch.object(
        hass.config_entries, "async_forward_entry_setups", side_effect=RuntimeError("platform broke")
    ):
        mock_http.get(DEVLST, body=device_list_xml, repeat=True)
        mock_http.get(GRPITM, body=group_item_xml, repeat=True)
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert sessions and all(session.closed for session in sessions)
    assert entry.entry_id not in hass.data.get(DOMAIN, {})
    assert integration_tasks() == []


async def test_cancelled_first_refresh_closes_session(hass, sessions):
    entry = make_entry()
    entry.add_to_hass(hass)
    with MockHTTP() as mock_http:
        mock_http.get(DEVLST, exception=asyncio.CancelledError())
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is not ConfigEntryState.LOADED
    assert sessions and all(session.closed for session in sessions)
    assert entry.entry_id not in hass.data.get(DOMAIN, {})


async def test_setup_reads_group_members_and_keeps_entity_identity(hass, loaded):
    entry, mock_http = loaded
    assert was_requested(mock_http, GRPITM)

    entities = er.async_get(hass)
    assert entities.async_get(BLIND).unique_id == f"{entry.entry_id}_1,01"
    assert entities.async_get(GROUP).unique_id == f"{entry.entry_id}_group_1"

    by_identifier = {
        identifier: device
        for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        for (_domain, identifier) in device.identifiers
    }
    controller = by_identifier[entry.entry_id]
    blind = by_identifier[f"{entry.entry_id}_1,01"]
    group = by_identifier[f"{entry.entry_id}_group_1"]
    assert blind.via_device_id == group.via_device_id == controller.id

    # OPEN | CLOSE | STOP | SET_POSITION for a motor; no SET_POSITION for a group.
    assert hass.states.get(BLIND).attributes["supported_features"] == 15
    assert hass.states.get(GROUP).attributes["supported_features"] == 11


@pytest.mark.parametrize(
    ("service", "entity_id", "extra", "url"),
    [
        ("open_cover", BLIND, {}, devcmd("01", "03")),
        ("close_cover", BLIND, {}, devcmd("01", "04")),
        ("stop_cover", BLIND, {}, devcmd("01", "02")),
        ("set_cover_position", BLIND, {"position": 100}, devcmd("01", "03")),
        ("set_cover_position", UNKNOWN_POSITION_BLIND, {"position": 0}, devcmd("05", "04", adr="10")),
        ("open_cover", GROUP, {}, grpcmd("03000000")),
        ("close_cover", GROUP, {}, grpcmd("04000000")),
        ("stop_cover", GROUP, {}, grpcmd("02000000")),
    ],
)
async def test_cover_services_reach_the_controller(hass, loaded, service, entity_id, extra, url):
    _entry, mock_http = loaded
    mock_http.get(url, body=OK)
    await hass.services.async_call("cover", service, {"entity_id": entity_id, **extra}, blocking=True)
    assert was_requested(mock_http, url)
    assert len(requested(mock_http, "cmd.xml")) == 1


async def test_failed_delivery_fails_the_service_call(hass, loaded):
    _entry, mock_http = loaded
    mock_http.get(devcmd("01", "03"), status=500)
    with pytest.raises(HomeAssistantError, match="Could not send 'open' to MBA 3"):
        await hass.services.async_call("cover", "open_cover", {"entity_id": BLIND}, blocking=True)


async def test_rejected_group_command_fails_the_call_and_is_not_retried(hass, loaded):
    _entry, mock_http = loaded
    mock_http.get(grpcmd("03000000"), body="<nice><result>1</result></nice>")
    with pytest.raises(HomeAssistantError, match="rejected"):
        await hass.services.async_call("cover", "open_cover", {"entity_id": GROUP}, blocking=True)
    assert len(requested(mock_http, "grpcmd")) == 1
    assert requested(mock_http, "devcmd") == []
    assert integration_tasks() == []  # no member check for a refused broadcast


async def test_intermediate_position_needs_a_known_position(hass, loaded):
    _entry, mock_http = loaded
    with pytest.raises(ServiceValidationError, match="does not report its position"):
        await hass.services.async_call(
            "cover", "set_cover_position", {"entity_id": UNKNOWN_POSITION_BLIND, "position": 50}, blocking=True
        )
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            "cover", "set_cover_position", {"entity_id": BLIND, "position": 150}, blocking=True
        )
    assert requested(mock_http, "devcmd") == []


async def test_unload_during_pending_group_recovery(hass, loaded, sessions):
    entry, mock_http = loaded
    mock_http.get(grpcmd("03000000"), body=OK)
    await hass.services.async_call("cover", "open_cover", {"entity_id": GROUP}, blocking=True)
    (verifier,) = integration_tasks()
    controller = hass.data[DOMAIN][entry.entry_id]["controller"]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert verifier.cancelled()
    assert integration_tasks() == []
    assert requested(mock_http, "devcmd") == []
    assert entry.entry_id not in hass.data[DOMAIN]
    assert len(sessions) == 1 and sessions[0].closed
    with pytest.raises(RuntimeError, match="closed"):
        await controller.get_all_device_status()
    assert len(sessions) == 1  # the closed controller opened nothing new


async def test_unload_during_timed_position(hass, loaded, monkeypatch):
    entry, mock_http = loaded
    sleeps = SleepControl()
    monkeypatch.setattr(cover_module, "asyncio", sleeps)
    mock_http.get(devcmd("01", "03"), body=OK)

    call = asyncio.create_task(
        hass.services.async_call(
            "cover", "set_cover_position", {"entity_id": BLIND, "position": 50}, blocking=True
        )
    )
    await sleeps.wait_for_sleepers(1)
    assert sleeps.pending[0][0] == pytest.approx(15.0)

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await finished(call) == [None]
    assert requested(mock_http, "devcmd") == [str(normalize_url(devcmd("01", "03")))]
    assert integration_tasks() == []
