"""Command arbitration shared by every cover of one Nice controller.

Each command issued through this integration takes a ticket the moment it
arrives. A ticket records which motors the command addresses, so delayed
follow-up work (the STOP that ends a timed position move, the direct re-send
to a group member that missed a broadcast) can tell whether a newer command
has reached the same motor since, and stand down if so.

Commands issued elsewhere (a wall remote, the Nice app, the `blinds` CLI)
are invisible here and cannot be arbitrated.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging

from .nice_protocol import NiceController

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class CommandTicket:
    """One command's place in the order of commands."""

    revision: int
    # Motors the command addresses; None when the group's members are unknown.
    devices: frozenset[str] | None


class GroupRecoveryGate:
    """Lets a group's member check re-send only where its command still stands."""

    def __init__(self, arbiter: CommandArbiter, ticket: CommandTicket, group_num: str) -> None:
        self._arbiter = arbiter
        self._ticket = ticket
        self._group_num = group_num

    def members_resolved(self, members: list[str]) -> None:
        """Record the group's members as the controller just reported them."""
        self._arbiter.set_group_members(self._group_num, members, self._ticket)

    async def send(self, device_id: str, command: str) -> bool:
        """Send to one member unless a newer command has addressed it."""
        return await self._arbiter.send_device(self._ticket, device_id, command)


class CommandArbiter:
    """Orders commands to one controller so that the newest one wins."""

    def __init__(self, controller: NiceController) -> None:
        self._controller = controller
        # Held only while one command is on the wire, never across a wait.
        self._lock = asyncio.Lock()
        self._revision = 0
        self._device_revision: dict[str, int] = {}
        # Revision of the newest command whose targets were unknown; it
        # supersedes older work on every motor.
        self._all_revision = 0
        self._group_members: dict[str, frozenset[str]] = {}
        self._tasks: set[asyncio.Task] = set()
        self._closed = False

    @property
    def closed(self) -> bool:
        """Return True once the integration is unloading."""
        return self._closed

    def claim_device(self, device_id: str) -> CommandTicket:
        """Take a ticket for a command to one motor. Never suspends."""
        self._revision += 1
        self._device_revision[device_id] = self._revision
        return CommandTicket(self._revision, frozenset((device_id,)))

    def claim_group(self, group_num: str) -> CommandTicket:
        """Take a ticket for a group command. Never suspends.

        With the group's members unknown, the ticket supersedes pending work
        on every motor: suppressing an unrelated follow-up is safer than
        letting a stale one act on a member.
        """
        self._revision += 1
        members = self._group_members.get(group_num)
        if members is None:
            self._all_revision = self._revision
        else:
            for device_id in members:
                self._device_revision[device_id] = self._revision
        return CommandTicket(self._revision, members)

    def set_group_members(
        self, group_num: str, members: list[str], ticket: CommandTicket | None = None
    ) -> None:
        """Cache a group's members; `ticket` is the group command that read them.

        An empty list is not trusted (unreadable rows decode to nothing): the
        group stays unknown, so its commands supersede work on every motor.
        """
        if not members:
            self._group_members.pop(group_num, None)
            return
        self._group_members[group_num] = frozenset(members)
        if ticket is None or ticket.devices is None:
            return
        # The ticket was taken with an older member list: it also reached
        # the members added since.
        for device_id in members:
            if device_id not in ticket.devices:
                self._device_revision[device_id] = max(
                    self._device_revision.get(device_id, 0), ticket.revision
                )

    def is_current(self, ticket: CommandTicket, device_id: str) -> bool:
        """Return True if no newer command has addressed the motor."""
        newest = max(self._device_revision.get(device_id, 0), self._all_revision)
        return newest <= ticket.revision

    def is_live(self, ticket: CommandTicket) -> bool:
        """Return True if the ticket's command still stands for some motor."""
        if self._closed:
            return False
        if ticket.devices is None:
            return self._all_revision <= ticket.revision
        return any(self.is_current(ticket, device_id) for device_id in ticket.devices)

    async def send_device(self, ticket: CommandTicket, device_id: str, command: str) -> bool:
        """Send a command to one motor; False if it was superseded or we are unloading."""
        async with self._lock:
            if self._closed or not self.is_current(ticket, device_id):
                return False
            await self._controller.send_command(device_id, command)
            return True

    async def send_group(self, ticket: CommandTicket, group_num: str, command: str) -> bool:
        """Send a native group command; False if we are unloading.

        Tickets are taken and the lock is joined without suspending in
        between, so broadcasts go out in ticket order and a newer command
        always lands after this one.
        """
        async with self._lock:
            if self._closed:
                return False
            await self._controller.send_group_command(group_num, command)
            return True

    def recovery_gate(self, ticket: CommandTicket, group_num: str) -> GroupRecoveryGate:
        """Return the gate a group's member check re-sends through."""
        return GroupRecoveryGate(self, ticket, group_num)

    async def async_prime(self, group_nums: list[str]) -> None:
        """Read each group's members so tickets can name the motors addressed."""
        for group_num in group_nums:
            try:
                members = await self._controller.get_group_members(group_num)
            except Exception as err:
                _LOGGER.debug("Could not read the members of group %s: %s", group_num, err)
                return
            self.set_group_members(group_num, members)

    def track(self, task: asyncio.Task) -> None:
        """Own a delayed follow-up task so unload can cancel and await it."""
        if self._closed:
            task.cancel()
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def async_close(self) -> None:
        """Stop sending and cancel every pending follow-up."""
        self._closed = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
