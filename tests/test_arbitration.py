"""Ordering tests: the newest command issued through the integration wins.

Every interleaving is driven by events (see fakes.py); no test waits on time.
"""
import asyncio
from unittest.mock import AsyncMock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.blinds_control import cover as cover_module
from custom_components.blinds_control.arbiter import CommandArbiter
from custom_components.blinds_control.cover import (
    BlindsCover,
    BlindsGroupCover,
    NiceStatusCoordinator,
)

from .fakes import FakeController, SleepControl, entered, finished

A, B, C = "1,01", "1,02", "1,03"
CLOSED = {"status_code": "05", "position": 0}
STOPPED_HALFWAY = {"status_code": "01", "position": 50}


async def drain():
    """Let every task that can run do so; a task parked on a lock or event stays put."""
    for _ in range(10):
        await asyncio.sleep(0)


class Rig:
    """Covers and groups sharing one controller, coordinator and arbiter."""

    def __init__(self, hass, status, members=None, primed=True):
        self.hass = hass
        self.controller = FakeController(status, members)
        self.coordinator = NiceStatusCoordinator(hass, self.controller)
        self.coordinator.data = status
        self.coordinator.last_update_success = True
        self.coordinator.async_request_refresh = AsyncMock()
        self.arbiter = CommandArbiter(self.controller)
        if primed:
            for group_num, group_members in (members or {}).items():
                self.arbiter.set_group_members(group_num, group_members)

    @property
    def sent(self):
        return self.controller.sent

    def cover(self, device_id):
        return BlindsCover(
            name=f"Blind {device_id}", unique_id=f"uid-{device_id}", controller=self.controller,
            coordinator=self.coordinator, device_id=device_id, move_time=30, arbiter=self.arbiter,
        )

    def group(self, group_num):
        group = BlindsGroupCover(
            name=f"Group {group_num}", unique_id=f"uid-group-{group_num}", group_num=group_num,
            controller=self.controller, coordinator=self.coordinator, arbiter=self.arbiter,
        )
        group.hass = self.hass
        return group


@pytest.fixture
def sleeps(monkeypatch):
    """Hold every sleep in the cover module (verify delay, travel time) until released."""
    control = SleepControl()
    monkeypatch.setattr(cover_module, "asyncio", control)
    return control


@pytest.fixture
async def make_rig(hass, sleeps):
    rigs = []

    def factory(status, members=None, primed=True):
        rigs.append(Rig(hass, status, members, primed))
        return rigs[-1]

    yield factory
    for rig in rigs:
        await rig.arbiter.async_close()
        await rig.coordinator.async_shutdown()


async def test_group_commands_go_out_one_at_a_time_in_arrival_order(make_rig):
    rig = make_rig({A: CLOSED, B: CLOSED}, {"1": [A], "2": [B]})
    first_entered, release_first = rig.controller.hold("group", "1", "open")

    first = asyncio.create_task(rig.group("1").async_open_cover())
    await entered(first_entered)
    second = asyncio.create_task(rig.group("2").async_close_cover())
    await drain()
    assert ("start", "group", "2", "close") not in rig.controller.log

    release_first.set()
    await finished(first, second)
    assert [entry for entry in rig.controller.log if entry[1] == "group"] == [
        ("start", "group", "1", "open"),
        ("done", "group", "1", "open"),
        ("start", "group", "2", "close"),
        ("done", "group", "2", "close"),
    ]


async def test_stop_waits_for_an_open_already_on_the_wire_and_lands_after_it(make_rig):
    """A request in flight cannot be recalled, so the newer STOP must follow it."""
    rig = make_rig({A: CLOSED})
    cover = rig.cover(A)
    open_entered, release_open = rig.controller.hold("device", A, "open")

    opening = asyncio.create_task(cover.async_open_cover())
    await entered(open_entered)
    stopping = asyncio.create_task(cover.async_stop_cover())
    await drain()
    assert ("start", "device", A, "stop") not in rig.controller.log

    release_open.set()
    await finished(opening, stopping)
    assert rig.sent == [("device", A, "open"), ("device", A, "stop")]


async def test_individual_stop_during_group_recovery_spares_that_member(make_rig, sleeps):
    """The STOP arrives after the member check has read the group, before it re-sends."""
    rig = make_rig({A: CLOSED, B: CLOSED}, {"1": [A, B]})
    group, cover_a = rig.group("1"), rig.cover(A)

    await group.async_open_cover()
    await sleeps.wait_for_sleepers(1)
    status_entered, release_status = rig.controller.hold("status")
    sleeps.release()
    await entered(status_entered)

    await cover_a.async_stop_cover()
    release_status.set()
    await finished(group._verify_task)

    # Neither blind moved, so both missed the broadcast; only B is re-sent.
    assert rig.sent == [("group", "1", "open"), ("device", A, "stop"), ("device", B, "open")]


async def test_overlapping_groups_newer_group_owns_the_shared_motor(make_rig, sleeps):
    status = {A: STOPPED_HALFWAY, B: STOPPED_HALFWAY, C: STOPPED_HALFWAY}
    rig = make_rig(status, {"1": [A, B], "2": [B, C]})
    first, second = rig.group("1"), rig.group("2")

    await first.async_open_cover()
    await second.async_close_cover()
    await sleeps.wait_for_sleepers(2)
    sleeps.release()
    await finished(first._verify_task, second._verify_task)

    assert rig.sent[:2] == [("group", "1", "open"), ("group", "2", "close")]
    assert sorted(rig.sent[2:]) == [("device", A, "open"), ("device", B, "close"), ("device", C, "close")]


async def test_group_command_cancels_a_members_timed_stop_but_not_a_strangers(make_rig, sleeps):
    rig = make_rig({A: CLOSED, C: CLOSED}, {"1": [A]})
    member, stranger = rig.cover(A), rig.cover(C)

    member_move = asyncio.create_task(member.async_set_cover_position(position=50))
    await sleeps.wait_for_sleepers(1)
    stranger_move = asyncio.create_task(stranger.async_set_cover_position(position=50))
    await sleeps.wait_for_sleepers(2)
    await rig.group("1").async_close_cover()

    sleeps.release(0)
    sleeps.release(1)
    await finished(member_move, stranger_move)
    assert rig.sent == [
        ("device", A, "open"),
        ("device", C, "open"),
        ("group", "1", "close"),
        ("device", C, "stop"),
    ]


async def test_group_with_unknown_members_supersedes_all_pending_work(make_rig, sleeps):
    """Until a group's members are known, its command outranks every pending follow-up."""
    rig = make_rig({A: CLOSED, C: CLOSED}, {"1": [A]}, primed=False)
    group, stranger = rig.group("1"), rig.cover(C)

    move = asyncio.create_task(stranger.async_set_cover_position(position=50))
    await sleeps.wait_for_sleepers(1)
    await group.async_open_cover()
    await sleeps.wait_for_sleepers(2)
    sleeps.release(0)
    await finished(move)
    assert ("device", C, "stop") not in rig.sent

    # The member check reads the group; from then on only its members are affected.
    sleeps.release(1)
    await finished(group._verify_task)
    move = asyncio.create_task(stranger.async_set_cover_position(position=50))
    await sleeps.wait_for_sleepers(3)
    await group.async_open_cover()
    sleeps.release(2)
    await finished(move)
    assert rig.sent[-1] == ("device", C, "stop")


async def test_timed_position_replaced_while_its_command_is_on_the_wire(make_rig, sleeps):
    rig = make_rig({A: CLOSED})
    cover = rig.cover(A)
    open_entered, release_open = rig.controller.hold("device", A, "open")

    moving = asyncio.create_task(cover.async_set_cover_position(position=50))
    await entered(open_entered)
    stopping = asyncio.create_task(cover.async_stop_cover())
    await drain()
    release_open.set()
    await finished(moving, stopping)

    assert rig.sent == [("device", A, "open"), ("device", A, "stop")]
    assert sleeps.pending == []  # no travel timer was started


async def test_unload_cancels_pending_recovery_and_timed_stop(make_rig, sleeps):
    rig = make_rig({A: CLOSED, B: CLOSED}, {"1": [A]})
    group, cover = rig.group("1"), rig.cover(B)

    await group.async_open_cover()
    move = asyncio.create_task(cover.async_set_cover_position(position=50))
    await sleeps.wait_for_sleepers(2)
    sent_before = list(rig.sent)

    await rig.arbiter.async_close()
    assert group._verify_task.cancelled()
    assert await finished(move) == [None]  # the service call ends quietly

    with pytest.raises(HomeAssistantError, match="unloading"):
        await cover.async_open_cover()
    with pytest.raises(HomeAssistantError, match="unloading"):
        await group.async_open_cover()
    assert rig.sent == sent_before
    assert len(sleeps.pending) == 2  # nothing new was scheduled


async def test_unload_while_group_command_is_on_the_wire_schedules_no_recovery(make_rig, sleeps):
    rig = make_rig({A: CLOSED}, {"1": [A]})
    group = rig.group("1")
    open_entered, release_open = rig.controller.hold("group", "1", "open")

    sending = asyncio.create_task(group.async_open_cover())
    await entered(open_entered)
    await rig.arbiter.async_close()
    release_open.set()
    await finished(sending)

    assert group._verify_task is None
    assert sleeps.pending == []


async def test_removing_entities_cancels_and_awaits_their_tasks(make_rig, sleeps):
    rig = make_rig({A: CLOSED, B: CLOSED}, {"1": [A]})
    group, cover = rig.group("1"), rig.cover(B)

    await group.async_open_cover()
    move = asyncio.create_task(cover.async_set_cover_position(position=50))
    await sleeps.wait_for_sleepers(2)
    timer = cover._move_task

    await group.async_will_remove_from_hass()
    await cover.async_will_remove_from_hass()
    assert group._verify_task.cancelled()
    assert timer.cancelled()
    assert await finished(move) == [None]
    assert rig.sent == [("group", "1", "open"), ("device", B, "open")]


async def test_cancelling_the_service_call_still_stops_the_blind_at_its_target(make_rig, sleeps):
    """A restarted script must not leave the blind running to its limit."""
    rig = make_rig({A: CLOSED})
    cover = rig.cover(A)

    move = asyncio.create_task(cover.async_set_cover_position(position=50))
    await sleeps.wait_for_sleepers(1)
    timer = cover._move_task
    move.cancel()
    await finished(move)
    assert move.cancelled()
    assert not timer.done()

    sleeps.release()
    await finished(timer)
    assert rig.sent == [("device", A, "open"), ("device", A, "stop")]

    # The surviving timer still yields to a newer command.
    move = asyncio.create_task(cover.async_set_cover_position(position=50))
    await sleeps.wait_for_sleepers(2)
    timer = cover._move_task
    move.cancel()
    await finished(move)
    await cover.async_close_cover()
    await finished(timer)
    assert timer.cancelled()
    sleeps.release()
    assert rig.sent[-1] == ("device", A, "close")


async def test_empty_member_list_is_treated_as_unknown(make_rig, sleeps):
    """A group cached as empty must not let a stale OPEN re-send follow a newer CLOSE."""
    rig = make_rig({A: STOPPED_HALFWAY}, {"1": []})
    rig.controller.members["1"] = [A]
    group = rig.group("1")
    open_entered, release_open = rig.controller.hold("group", "1", "open")

    opening = asyncio.create_task(group.async_open_cover())
    await entered(open_entered)
    closing = asyncio.create_task(group.async_close_cover())
    await drain()
    release_open.set()
    await finished(opening, closing)
    await sleeps.wait_for_sleepers(1)
    sleeps.release()
    await finished(group._verify_task)

    assert rig.sent == [("group", "1", "open"), ("group", "1", "close"), ("device", A, "close")]
    assert len(sleeps.pending) == 1  # the superseded OPEN scheduled no member check


def test_ticket_from_a_stale_member_list_covers_members_added_since():
    arbiter = CommandArbiter(FakeController())
    arbiter.set_group_members("1", [A])
    older = arbiter.claim_device(B)
    group_ticket = arbiter.claim_group("1")
    assert arbiter.is_current(older, B)  # B is not yet known to be in the group

    arbiter.set_group_members("1", [A, B], group_ticket)
    assert not arbiter.is_current(older, B)
    assert arbiter.is_current(group_ticket, B)


def test_newer_individual_command_is_not_displaced_by_a_late_member_list():
    arbiter = CommandArbiter(FakeController())
    arbiter.set_group_members("1", [A])
    group_ticket = arbiter.claim_group("1")
    newer = arbiter.claim_device(B)

    arbiter.set_group_members("1", [A, B], group_ticket)
    assert arbiter.is_current(newer, B)
    assert not arbiter.is_current(group_ticket, B)
