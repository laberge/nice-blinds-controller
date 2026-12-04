"""Tests for the NiceController HTTP protocol layer."""
import asyncio
import base64

import aiohttp
import pytest

from custom_components.blinds_control.nice_protocol import (
    NiceCommandError,
    NiceController,
    check_members,
    unresponsive_members,
)

from .conftest import BASE_URL
from .http_mock import MockHTTP, normalize_url


def make_controller(http_config):
    return NiceController(http_config)


async def test_discover_devices_parses_and_converts(http_config, device_list_xml):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=200, body=device_list_xml)
        devices = await controller.discover_devices()
    await controller.cleanup()

    by_id = {d["id"]: d for d in devices}
    # Only installed devices; adr hex -> decimal, ept normalized to uppercase hex.
    assert set(by_id) == {"1,01", "1,0F", "10,05"}
    assert by_id["1,01"]["name"] == "MBA 3"
    assert by_id["1,01"]["adr"] == "1"
    assert by_id["1,01"]["ept"] == "01"
    assert by_id["1,0F"]["ept"] == "0F"  # reported as "0f" in the XML
    assert by_id["10,05"]["adr"] == "10"  # adr "0A" -> 10


async def test_get_all_device_status(http_config, device_list_xml):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=200, body=device_list_xml)
        status = await controller.get_all_device_status()
    await controller.cleanup()

    assert status["1,01"]["position"] == 0
    assert status["1,01"]["status_code"] == "05"
    assert status["1,0F"]["position"] == 100
    assert status["10,05"]["position"] is None  # pos="255" means unknown
    assert "1,20" not in status  # not installed


async def test_get_device_status_single(http_config, device_list_xml):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=200, body=device_list_xml)
        status = await controller.get_device_status("1,0F")
    await controller.cleanup()
    assert status["position"] == 100


@pytest.mark.parametrize(
    ("command", "code"),
    [("open", "03"), ("close", "04"), ("stop", "02")],
)
async def test_send_command_builds_url(http_config, command, code):
    controller = make_controller(http_config)
    url = f"{BASE_URL}/cgi/devcmd.xml?adr=1&ept=0F&cmd={code}"
    with MockHTTP() as m:
        m.get(url, status=200, body="<r/>")
        await controller.send_command("1,0F", command)
        m.assert_called_once_with(
            url, headers={"Authorization": "Basic " + base64.b64encode(b"user:pass").decode()}
        )
    await controller.cleanup()


async def test_send_command_invalid_device_id_makes_no_request(http_config):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        await controller.send_command("not-valid", "open")
        assert len(m.requests) == 0  # returned before any HTTP call
    await controller.cleanup()


async def test_send_command_unknown_command_makes_no_request(http_config):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        await controller.send_command("1,0F", "wiggle")
        assert len(m.requests) == 0
    await controller.cleanup()


async def test_send_command_raises_on_http_error(http_config):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/devcmd.xml?adr=1&ept=01&cmd=04", status=500)
        with pytest.raises(aiohttp.ClientError):
            await controller.send_command("1,01", "close")
    await controller.cleanup()


async def test_discover_groups_skips_disabled(http_config, group_list_xml):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/grplst.xml", status=200, body=group_list_xml)
        groups = await controller.discover_groups()
    await controller.cleanup()
    assert [g["num"] for g in groups] == ["1", "3"]
    assert groups[0]["name"] == "Office"


@pytest.mark.parametrize(
    ("command", "dat"),
    [("open", "03000000"), ("close", "04000000"), ("stop", "02000000")],
)
async def test_send_group_command(http_config, command, dat):
    controller = make_controller(http_config)
    url = f"{BASE_URL}/cgi/grpcmd.xml?req=R&num=1&dat={dat}"
    with MockHTTP() as m:
        m.get(url, status=200, body="<grpcmd><result>0</result></grpcmd>")
        await controller.send_group_command("1", command)
        m.assert_called_once()
    await controller.cleanup()


async def test_get_group_members_decodes_bitmask(http_config, group_item_xml):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/grpitm.xml?num=1", status=200, body=group_item_xml)
        assert await controller.get_group_members("1") == ["1,01", "1,0F"]
    await controller.cleanup()


def _status(code, position):
    return {"status_code": code, "position": position}


@pytest.mark.parametrize(
    ("command", "before", "after", "missed"),
    [
        # Still closed after "open": missed it.
        ("open", _status("05", 0), _status("05", 0), True),
        ("open", _status("05", 0), _status("02", 12), False),
        # Already at the target: nothing to do.
        ("open", _status("04", 100), _status("04", 100), False),
        ("close", _status("04", 100), _status("04", 100), True),
        ("close", _status("04", 100), _status("03", 80), False),
        # Stopped part-way by someone else since the command: it did react.
        ("open", _status("05", 0), _status("01", 30), False),
        ("stop", _status("02", 10), _status("02", 40), True),
        ("stop", _status("02", 10), _status("01", 40), False),
        # Kept closing after "open": its position changed, but the wrong way.
        ("open", _status("03", 70), _status("03", 50), True),
        ("close", _status("02", 30), _status("02", 50), True),
        # Already opening with no position reported: it is doing what was asked.
        ("open", _status("02", None), _status("02", None), False),
        ("close", _status("03", None), _status("03", None), False),
        ("open", _status("02", 20), _status("02", 60), False),
        # "Opening" frozen at one known position since before the command: stale.
        ("open", _status("02", 40), _status("02", 40), True),
        # At the limit by status, though no position is reported.
        ("open", _status("05", 0), _status("04", None), False),
        ("close", _status("04", 100), _status("05", None), False),
    ],
)
def test_unresponsive_members(command, before, after, missed):
    result = unresponsive_members(command, ["1,01"], {"1,01": before}, {"1,01": after})
    assert result == (["1,01"] if missed else [])


def test_unresponsive_members_skips_devices_without_status():
    assert unresponsive_members("open", ["1,01", "1,02"], {}, {"1,01": _status("05", 0)}) == []


def test_check_members_reports_what_it_cannot_judge():
    before = {"1,02": _status("05", 0), "1,04": _status("05", 0)}
    after = {
        "1,02": _status("05", 0),   # unchanged: missed
        "1,03": _status("01", 40),  # stopped part-way, no snapshot from before: cannot tell
        "1,05": _status("03", 40),  # closing after "open": missed even without a snapshot
    }
    check = check_members("open", ["1,01", "1,02", "1,03", "1,04", "1,05"], before, after)
    assert check.missed == ["1,02", "1,05"]
    # 1,01 and 1,04 have no status after the command.
    assert check.unknown == ["1,01", "1,03", "1,04"]

    stop = check_members("stop", ["1,01", "1,05"], before, after)
    assert (stop.missed, stop.unknown) == (["1,05"], ["1,01"])


class _Gate:
    """A recovery gate that withholds the re-send for chosen members."""

    def __init__(self, controller, withhold=(), error=None):
        self.controller, self.withhold, self.error = controller, withhold, error
        self.members = None

    def members_resolved(self, members):
        self.members = members

    async def send(self, device_id, command):
        if self.error is not None:
            raise self.error
        if device_id in self.withhold:
            return False
        await self.controller.send_command(device_id, command)
        return True


def _group_of_two_closed(m, device_list_xml, group_item_xml):
    """Group 1 holds 1,01 and 1,0F; both still report closed after an open."""
    m.get(f"{BASE_URL}/cgi/grpitm.xml?num=1", status=200, body=group_item_xml)
    m.get(
        f"{BASE_URL}/cgi/devlst.xml",
        status=200,
        body=device_list_xml.replace('sta="04" pos="100"', 'sta="05" pos="0"'),
    )
    return {"1,01": _status("05", 0), "1,0F": _status("05", 0)}


async def test_resend_continues_after_one_member_fails(http_config, device_list_xml, group_item_xml, caplog):
    controller = make_controller(http_config)
    second = f"{BASE_URL}/cgi/devcmd.xml?adr=1&ept=0F&cmd=03"
    with MockHTTP() as m:
        before = _group_of_two_closed(m, device_list_xml, group_item_xml)
        m.get(f"{BASE_URL}/cgi/devcmd.xml?adr=1&ept=01&cmd=03", status=500)
        m.get(second, status=200, body="<ok/>")
        assert await controller.resend_to_unresponsive("1", "open", before) == ["1,0F"]
        assert ("GET", normalize_url(second)) in m.requests
    assert "could not re-send 'open' to 1,01" in caplog.text
    await controller.cleanup()


async def test_resend_goes_through_the_gate(http_config, device_list_xml, group_item_xml):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        before = _group_of_two_closed(m, device_list_xml, group_item_xml)
        m.get(f"{BASE_URL}/cgi/devcmd.xml?adr=1&ept=0F&cmd=03", status=200, body="<ok/>")
        gate = _Gate(controller, withhold={"1,01"})
        assert await controller.resend_to_unresponsive("1", "open", before, gate=gate) == ["1,0F"]
        assert gate.members == ["1,01", "1,0F"]
        assert not any("ept=01" in str(url) for (_method, url) in m.requests)
    await controller.cleanup()


async def test_resend_lets_cancellation_through(http_config, device_list_xml, group_item_xml):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        before = _group_of_two_closed(m, device_list_xml, group_item_xml)
        gate = _Gate(controller, error=asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await controller.resend_to_unresponsive("1", "open", before, gate=gate)
    await controller.cleanup()


async def test_resend_reports_members_without_status(http_config, device_list_xml, group_item_xml, caplog):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/grpitm.xml?num=1", status=200, body=group_item_xml)
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=200, body=device_list_xml.replace('ept="0f"', 'ept="1f"'))
        assert await controller.resend_to_unresponsive("1", "close", {}) == []
        assert not any("devcmd" in str(url) for (_method, url) in m.requests)
    assert "no usable status for 1,0F" in caplog.text
    await controller.cleanup()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("<nice><result>1</result></nice>", "rejected group command 'open' \\(result 1\\)"),
        ("not xml at all", "Unreadable answer"),
    ],
)
async def test_send_group_command_refused_or_unreadable_raises_once(http_config, body, message):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/grpcmd.xml?req=R&num=1&dat=03000000", status=200, body=body, repeat=True)
        with pytest.raises(NiceCommandError, match=message):
            await controller.send_group_command("1", "open")
        m.assert_called_once()
    await controller.cleanup()


async def test_closed_controller_refuses_requests_and_opens_no_session(http_config):
    controller = make_controller(http_config)
    await controller.cleanup()
    with MockHTTP() as m:
        with pytest.raises(RuntimeError, match="closed"):
            await controller.send_command("1,01", "open")
        assert not m.requests
    assert controller._http_session is None


async def test_resend_to_unresponsive(http_config, device_list_xml, group_item_xml):
    """Only the member that ignored the group command gets a direct command."""
    controller = make_controller(http_config)
    before = {"1,01": _status("05", 0), "1,0F": _status("05", 0)}
    resend = f"{BASE_URL}/cgi/devcmd.xml?adr=1&ept=01&cmd=03"
    with MockHTTP() as m:
        m.get(f"{BASE_URL}/cgi/grpitm.xml?num=1", status=200, body=group_item_xml)
        m.get(f"{BASE_URL}/cgi/devlst.xml", status=200, body=device_list_xml)
        m.get(resend, status=200, body="<ok/>")
        assert await controller.resend_to_unresponsive("1", "open", before) == ["1,01"]
        assert len(m.requests) == 3
    await controller.cleanup()


async def test_test_connection_ok(http_config):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        m.get(BASE_URL, status=200)
        assert await controller.test_connection() is True
    await controller.cleanup()


async def test_test_connection_failure_returns_false(http_config):
    controller = make_controller(http_config)
    with MockHTTP() as m:
        m.get(BASE_URL, exception=aiohttp.ClientError("boom"))
        assert await controller.test_connection() is False
    await controller.cleanup()


async def test_cleanup_closes_session(http_config):
    controller = make_controller(http_config)
    await controller._ensure_initialized()
    assert controller._http_session is not None
    await controller.cleanup()
    assert controller._http_session is None


def test_auth_headers_none_without_credentials():
    controller = NiceController({"base_url": BASE_URL})
    assert controller._auth_headers() is None


def test_url_strips_trailing_slash():
    controller = NiceController({"base_url": "http://x/"})
    assert controller._url("cgi/devlst.xml") == "http://x/cgi/devlst.xml"
