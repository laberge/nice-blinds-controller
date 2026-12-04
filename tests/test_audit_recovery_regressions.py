"""Regressions from the v1.9.13 audit: a newer command beats older follow-up work."""

import asyncio
from unittest.mock import AsyncMock

from custom_components.blinds_control import cover as cover_module
from custom_components.blinds_control.cover import (
    BlindsCover,
    BlindsGroupCover,
    NiceStatusCoordinator,
)


async def test_newer_group_stop_supersedes_inflight_open(hass, monkeypatch):
    """An open delayed in refresh cannot install recovery after a newer STOP."""
    monkeypatch.setattr(cover_module, "GROUP_VERIFY_DELAY", 0)
    before = {"1,01": {"status_code": "05", "position": 0}}
    controller = AsyncMock()
    controller.get_all_device_status.return_value = before
    controller.resend_to_unresponsive.return_value = []
    coordinator = NiceStatusCoordinator(hass, controller)
    coordinator.data = before
    coordinator.last_update_success = True
    group = BlindsGroupCover(
        name="Office", unique_id="audit-group", group_num="1",
        controller=controller, coordinator=coordinator,
    )
    group.hass = hass
    refresh_entered, release_refresh = asyncio.Event(), asyncio.Event()
    refresh_calls = 0

    async def refresh():
        nonlocal refresh_calls
        refresh_calls += 1
        if refresh_calls == 1:
            refresh_entered.set()
            await release_refresh.wait()

    monkeypatch.setattr(coordinator, "async_request_refresh", AsyncMock(side_effect=refresh))
    verifier_tasks = []
    create_background_task = hass.async_create_background_task

    def track_verifier(coro, name, *args, **kwargs):
        task = create_background_task(coro, name, *args, **kwargs)
        verifier_tasks.append(task)
        return task

    monkeypatch.setattr(hass, "async_create_background_task", track_verifier)
    opening = asyncio.create_task(group.async_open_cover())
    try:
        await asyncio.wait_for(refresh_entered.wait(), timeout=1)
        await group.async_stop_cover()
        release_refresh.set()
        await opening
        await asyncio.gather(*verifier_tasks, return_exceptions=True)
        sent = [call.args[1] for call in controller.send_group_command.await_args_list]
        recovered = [call.args[1] for call in controller.resend_to_unresponsive.await_args_list]
        assert sent == ["open", "stop"]
        assert recovered == ["stop"], f"Recovery after the newer STOP was {recovered!r}"
    finally:
        release_refresh.set()
        opening.cancel()
        for task in verifier_tasks:
            task.cancel()
        await asyncio.gather(opening, *verifier_tasks, return_exceptions=True)
        await coordinator.async_shutdown()


async def test_newer_close_supersedes_old_position_stop(hass, monkeypatch):
    """A prior timed position must not stop a subsequent close command."""
    data = {"1,01": {"status_code": "05", "position": 0}}
    controller = AsyncMock()
    controller.get_all_device_status.return_value = data
    coordinator = NiceStatusCoordinator(hass, controller)
    coordinator.data = data
    coordinator.last_update_success = True
    monkeypatch.setattr(coordinator, "async_request_refresh", AsyncMock())
    cover = BlindsCover(
        name="Audit Blind", unique_id="audit-blind", controller=controller,
        coordinator=coordinator, device_id="1,01", move_time=30,
    )
    cover.hass = hass
    timer_entered, release_timer = asyncio.Event(), asyncio.Event()

    class ControlledAsyncio:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def sleep(self, duration):
            if duration <= 0:
                await asyncio.sleep(0)
                return
            timer_entered.set()
            await release_timer.wait()

    # Only the cover module sees this controlled sleep; the real loop is intact.
    monkeypatch.setattr(cover_module, "asyncio", ControlledAsyncio())
    movement = asyncio.create_task(cover.async_set_cover_position(position=50))
    try:
        await asyncio.wait_for(timer_entered.wait(), timeout=1)
        await cover.async_close_cover()
        release_timer.set()
        await movement
        commands = [call.args[1] for call in controller.send_command.await_args_list]
        assert commands == ["open", "close"], f"The older operation sent {commands!r}"
    finally:
        release_timer.set()
        movement.cancel()
        await asyncio.gather(movement, return_exceptions=True)
        await coordinator.async_shutdown()
