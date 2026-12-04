"""Platform for Blinds Control cover integration."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from homeassistant.components.cover import (
    ATTR_POSITION,
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import DOMAIN
from .arbiter import CommandArbiter, CommandTicket
from .coordinator import NiceStatusCoordinator
from .nice_protocol import STATUS_CLOSING, STATUS_OPENING, NiceController

_LOGGER = logging.getLogger(__name__)

# Seconds to wait after a group command before checking that every member
# reacted. The controller's status can trail a motor by about five seconds.
GROUP_VERIFY_DELAY = 6


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Blinds Control cover platform."""
    entry_runtime = hass.data[DOMAIN][config_entry.entry_id]
    controller = entry_runtime["controller"]
    coordinator = entry_runtime["coordinator"]
    arbiter = entry_runtime["arbiter"]
    move_time = config_entry.data.get("move_time", 30)

    # Create cover entities for all devices
    entities = []
    devices = config_entry.data.get("devices", [])

    for device in devices:
        entity = BlindsCover(
            name=device["name"],
            unique_id=f"{config_entry.entry_id}_{device['id']}",
            controller=controller,
            coordinator=coordinator,
            device_id=device["id"],
            move_time=move_time,
            entry_id=config_entry.entry_id,
            controller_device_id=entry_runtime["controller_device_id"],
            device_info=device,
            arbiter=arbiter,
        )
        entities.append(entity)

    # Create group entities if configured (controller native groups)
    groups = config_entry.data.get("groups", [])
    for group in groups:
        group_name = group.get("name", "")
        group_num = group.get("num", "")

        if group_num:
            group_entity = BlindsGroupCover(
                name=group_name,
                unique_id=f"{config_entry.entry_id}_group_{group_num}",
                group_num=group_num,
                controller=controller,
                coordinator=coordinator,
                entry_id=config_entry.entry_id,
                controller_device_id=entry_runtime["controller_device_id"],
                arbiter=arbiter,
            )
            entities.append(group_entity)

    async_add_entities(entities, True)


async def _cancel_and_wait(task: asyncio.Task | None) -> None:
    """Cancel a follow-up task and wait until it has finished."""
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class BlindsCover(CoordinatorEntity[dict[str, dict[str, Any]]], CoverEntity):
    """Representation of a Blinds Control cover."""

    _attr_device_class = CoverDeviceClass.BLIND
    _attr_supported_features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
    )

    def __init__(
        self,
        name: str,
        unique_id: str,
        controller: NiceController,
        coordinator: NiceStatusCoordinator,
        device_id: str,
        move_time: int = 30,
        entry_id: str | None = None,
        controller_device_id: str | None = None,
        device_info: dict | None = None,
        arbiter: CommandArbiter | None = None,
    ) -> None:
        """Initialize the blind."""
        super().__init__(coordinator)
        self._attr_name = name
        self._attr_unique_id = unique_id
        self._controller = controller
        self._arbiter = arbiter or CommandArbiter(controller)
        self._device_id = device_id
        self._move_time = move_time
        self._attr_should_poll = False
        # The pending STOP of a timed position move.
        self._move_task: asyncio.Task | None = None

        if device_info:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"{entry_id}_{device_id}")},
                name=name,
                manufacturer="Nice S.p.A.",
                model=device_info.get("module", "Nice Blind Motor"),
                sw_version=device_info.get("adr", "1"),
                via_device_id=controller_device_id,
            )

    @property
    def _status(self) -> dict[str, Any] | None:
        """Return cached status for this device."""
        if not self.coordinator.data:
            return None
        return self.coordinator.data.get(self._device_id)

    @property
    def available(self) -> bool:
        """Return True if the controller is reachable and reporting this device."""
        return self.coordinator.last_update_success and self._status is not None

    @property
    def current_cover_position(self) -> int | None:
        """Return current position of cover (0 closed, 100 open)."""
        if not (status := self._status):
            return None
        return status.get("position")

    @property
    def is_opening(self) -> bool:
        """Return if the cover is opening."""
        status = self._status
        return status is not None and status.get("status_code") == STATUS_OPENING

    @property
    def is_closing(self) -> bool:
        """Return if the cover is closing."""
        status = self._status
        return status is not None and status.get("status_code") == STATUS_CLOSING

    @property
    def is_closed(self) -> bool | None:
        """Return if the cover is closed."""
        position = self.current_cover_position
        if position is None:
            return None
        return position == 0

    def _claim(self) -> CommandTicket:
        """Take the newest ticket for this motor and drop a pending timed STOP.

        Runs without suspending, so commands rank in the order they arrive.
        """
        ticket = self._arbiter.claim_device(self._device_id)
        if self._move_task is not None:
            self._move_task.cancel()
        return ticket

    async def _send(self, ticket: CommandTicket, command: str) -> bool:
        """Send one command; False if a newer command replaced it first."""
        try:
            sent = await self._arbiter.send_device(ticket, self._device_id, command)
        except Exception as err:
            _LOGGER.error("Error sending '%s' to blinds %s: %s", command, self.name, err)
            raise HomeAssistantError(
                f"Could not send '{command}' to {self.name}: {err}"
            ) from err
        if not sent and self._arbiter.closed:
            raise HomeAssistantError(
                f"Could not send '{command}' to {self.name}: the integration is unloading"
            )
        return sent

    async def _command(self, command: str) -> None:
        """Send open, close or stop as the newest command for this motor."""
        _LOGGER.debug("Sending '%s' to blinds: %s", command, self.name)
        ticket = self._claim()
        try:
            await self._send(ticket, command)
        finally:
            await self.coordinator.async_request_refresh()

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open the cover."""
        await self._command("open")

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the cover."""
        await self._command("close")

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover."""
        await self._command("stop")

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move the cover to a specific position.

        The controller has no go-to-position command: an intermediate target
        is reached by moving for a share of `move_time` and then stopping.
        """
        position = kwargs.get(ATTR_POSITION)
        if isinstance(position, bool) or not isinstance(position, (int, float)) or not 0 <= position <= 100:
            raise ServiceValidationError(f"Position must be between 0 and 100, got {position!r}")
        _LOGGER.debug("Setting blinds %s to position: %s", self.name, position)

        # The motor stops at its own limit, so the ends need no timing and
        # work with the current position unknown.
        if position == 100:
            await self._command("open")
            return
        if position == 0:
            await self._command("close")
            return

        current = self.current_cover_position
        if current is None:
            raise ServiceValidationError(
                f"{self.name} does not report its position, so it cannot be moved to {position}%. "
                "Open or close it fully first."
            )
        if position == current:
            # Already there; only a blind still travelling needs a command.
            if self.is_opening or self.is_closing:
                await self._command("stop")
            return

        ticket = self._claim()
        duration = abs(position - current) / 100.0 * self._move_time
        timer = None
        try:
            if not await self._send(ticket, "open" if position > current else "close"):
                return
            if not self._arbiter.is_current(ticket, self._device_id):
                # Replaced while the command was on the wire: no STOP to time.
                return
            timer = self._move_task = self.coordinator.hass.async_create_background_task(
                self._timed_stop(ticket, duration),
                f"blinds_control timed stop {self._device_id}",
            )
            self._arbiter.track(timer)
            # Shielded: if this call is cancelled (a restarted script, a
            # timeout) the blind must still stop at its target.
            await asyncio.shield(timer)
        except asyncio.CancelledError:
            # A newer command or an unload cancelled the timer. Only pass the
            # cancellation on when this call itself was cancelled.
            if timer is None or not timer.cancelled() or asyncio.current_task().cancelling():
                raise
        finally:
            if timer is not None and timer.done() and self._move_task is timer:
                self._move_task = None
            await self.coordinator.async_request_refresh()

    async def _timed_stop(self, ticket: CommandTicket, duration: float) -> None:
        """Stop the blind when its travel time is up, unless a newer command took over."""
        await asyncio.sleep(duration)
        if not await self._send(ticket, "stop"):
            _LOGGER.debug("Skipping timed stop of %s: a newer command replaced it", self.name)

    async def async_will_remove_from_hass(self) -> None:
        """Cancel a pending timed STOP and wait for it to finish."""
        await _cancel_and_wait(self._move_task)
        await super().async_will_remove_from_hass()


class BlindsGroupCover(
    CoordinatorEntity[dict[str, dict[str, Any]]], CoverEntity
):
    """Representation of a Nice controller group."""

    _attr_device_class = CoverDeviceClass.BLIND
    # Groups execute pre-programmed controller actions and report no state back.
    _attr_assumed_state = True
    _attr_supported_features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
    )

    def __init__(
        self,
        name: str,
        unique_id: str,
        group_num: str,
        controller: NiceController,
        coordinator: NiceStatusCoordinator,
        entry_id: str | None = None,
        controller_device_id: str | None = None,
        arbiter: CommandArbiter | None = None,
    ) -> None:
        """Initialize the blind group using controller's native groups."""
        super().__init__(coordinator)
        self._attr_name = name
        self._attr_unique_id = unique_id
        self._group_num = group_num
        self._controller = controller
        self._arbiter = arbiter or CommandArbiter(controller)
        self._attr_should_poll = False
        self._verify_task: asyncio.Task | None = None

        if entry_id:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"{entry_id}_group_{group_num}")},
                name=f"{name} (Group)",
                manufacturer="Nice S.p.A.",
                model="Controller Group",
                via_device_id=controller_device_id,
            )

    @property
    def available(self) -> bool:
        """Return True if the controller is reachable."""
        return self.coordinator.last_update_success

    @property
    def current_cover_position(self) -> int | None:
        """Return position - groups don't track position."""
        return None

    @property
    def is_opening(self) -> bool:
        """Return if group is opening."""
        return False

    @property
    def is_closing(self) -> bool:
        """Return if group is closing."""
        return False

    @property
    def is_closed(self) -> bool | None:
        """Return None - groups don't track state."""
        return None

    async def _send(self, command: str) -> None:
        """Send a group command, then check that every member reacted."""
        _LOGGER.debug("Sending '%s' to controller group: %s (num: %s)", command, self.name, self._group_num)
        # Ticket first, before anything can suspend: commands rank in the
        # order they arrive, and this one outranks the pending member check.
        ticket = self._arbiter.claim_group(self._group_num)
        if self._verify_task is not None:
            self._verify_task.cancel()
        before = self.coordinator.data or {}
        try:
            sent = await self._arbiter.send_group(ticket, self._group_num, command)
        except Exception as err:
            # A rejected or unreadable answer gets no member check: re-sending
            # to every member would repeat a command the controller refused.
            _LOGGER.error("Error sending '%s' to group %s: %s", command, self.name, err)
            raise HomeAssistantError(
                f"Could not send '{command}' to group {self.name}: {err}"
            ) from err
        if not sent:
            raise HomeAssistantError(
                f"Could not send '{command}' to group {self.name}: the integration is unloading"
            )
        await self.coordinator.async_request_refresh()
        # A newer command, or an unload, may have arrived during the refresh.
        if not self._arbiter.is_live(ticket):
            return
        task = self._verify_task = self.hass.async_create_background_task(
            self._verify(ticket, command, before), f"blinds_control verify group {self._group_num}"
        )
        self._arbiter.track(task)

    async def _verify(
        self, ticket: CommandTicket, command: str, before: dict[str, dict[str, Any]]
    ) -> None:
        """Re-send the command to members that missed the group broadcast.

        Best effort: it compares polled status, which can lag the motors, and
        each re-send goes out only if no newer command has reached that member.
        """
        await asyncio.sleep(GROUP_VERIFY_DELAY)
        if not self._arbiter.is_live(ticket):
            return
        try:
            missed = await self._controller.resend_to_unresponsive(
                self._group_num, command, before,
                gate=self._arbiter.recovery_gate(ticket, self._group_num),
            )
        except Exception as err:
            _LOGGER.debug("Could not verify group %s: %s", self.name, err)
            return
        if missed:
            _LOGGER.warning(
                "Group %s: %s did not react to '%s'; sent it to them directly",
                self.name, ", ".join(missed), command,
            )
            await self.coordinator.async_request_refresh()

    async def async_will_remove_from_hass(self) -> None:
        """Cancel a pending member check and wait for it to finish."""
        await _cancel_and_wait(self._verify_task)
        await super().async_will_remove_from_hass()

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open all covers in the group using controller's native group command."""
        await self._send("open")

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close all covers in the group using controller's native group command."""
        await self._send("close")

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop all covers in the group using controller's native group command."""
        await self._send("stop")
