"""Event-controlled stand-ins for ordering tests. Nothing here waits on a clock."""
import asyncio

from custom_components.blinds_control.nice_protocol import NiceController

# Fails a test that would otherwise hang; never part of the expected ordering.
GUARD_TIMEOUT = 2


class FakeController:
    """A controller that records every request and can hold one mid-flight.

    A key is ("device", device_id, command), ("group", group_num, command),
    ("members", group_num) or ("status",).
    """

    def __init__(self, status=None, members=None):
        self.status = status or {}
        self.members = members or {}
        self.log = []
        self.fail = {}
        self._holds = {}

    def hold(self, *key):
        """Make the next request with this key wait; returns (entered, release)."""
        entered, release = asyncio.Event(), asyncio.Event()
        self._holds[key] = (entered, release)
        return entered, release

    async def _request(self, *key):
        self.log.append(("start", *key))
        if key in self._holds:
            entered, release = self._holds.pop(key)
            entered.set()
            await release.wait()
        if key in self.fail:
            raise self.fail[key]
        self.log.append(("done", *key))

    @property
    def sent(self):
        """Commands that completed, in order."""
        return [entry[1:] for entry in self.log if entry[0] == "done" and entry[1] in ("device", "group")]

    async def send_command(self, device_id, command):
        await self._request("device", device_id, command)

    async def send_group_command(self, group_num, command):
        await self._request("group", group_num, command)

    async def get_group_members(self, group_num):
        await self._request("members", group_num)
        return list(self.members[group_num])

    async def get_all_device_status(self):
        await self._request("status")
        return self.status

    async def resend_to_unresponsive(self, *args, **kwargs):
        """The integration's real member check, over this fake's requests."""
        return await NiceController.resend_to_unresponsive(self, *args, **kwargs)


class SleepControl:
    """Replaces a module's `asyncio` so each sleep waits for the test to release it."""

    def __init__(self):
        self.pending = []
        self._arrived = asyncio.Event()

    def __getattr__(self, name):
        return getattr(asyncio, name)

    async def sleep(self, duration):
        release = asyncio.Event()
        self.pending.append((duration, release))
        self._arrived.set()
        await release.wait()

    async def wait_for_sleepers(self, count):
        """Wait until `count` sleeps have started."""
        while len(self.pending) < count:
            self._arrived.clear()
            await asyncio.wait_for(self._arrived.wait(), GUARD_TIMEOUT)

    def release(self, index=None):
        """Let one sleep (or all of them) return."""
        for _duration, release in self.pending if index is None else [self.pending[index]]:
            release.set()


async def entered(event):
    """Wait for a held request to start."""
    await asyncio.wait_for(event.wait(), GUARD_TIMEOUT)


async def finished(*tasks):
    """Wait for tasks to end, swallowing cancellation."""
    return await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), GUARD_TIMEOUT)
