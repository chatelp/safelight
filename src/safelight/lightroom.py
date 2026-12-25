"""Opens Lightroom Classic when a tool needs it and it is closed (macOS).

Done once, before the tool sends anything: a tool that sends many commands never waits
again, nor opens Lightroom again if the user quits it meanwhile.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable

from .hub_client import HubClient, HubUnavailable
from .paths import default_home

BUNDLE_ID = "com.adobe.LightroomClassicCC7"
PROCESS = "Adobe Lightroom Classic"
# How long a tool waits for Lightroom to open and its plugin to connect.
OPEN_WAIT_S = 40.0
# The same when Lightroom has been open for a while: the plugin reconnects within seconds,
# or it is off, or a dialog is waiting for the user.
RECONNECT_WAIT_S = 10.0
STARTING_S = 120.0  # a Lightroom process younger than this may still be starting
# AI clients often give up on a tool after 60 s, while its work goes on. After a wait
# longer than this, the tool does nothing and asks to be called again.
LATE_S = 20.0
CHECK_EVERY_S = 0.5

Progress = Callable[[float, float, str], Awaitable[None]]

STARTING = (
    "Safelight opened Lightroom Classic, which is still starting. Nothing was done. Call "
    "this tool again in a few seconds; if Lightroom still does not connect, ask the user to "
    "look at it: it may be waiting for an answer in a dialog."
)
READY = "Lightroom Classic is now open. Nothing was done yet: call this tool again."
NO_PLUGIN = (
    "Lightroom Classic is open, but the Safelight plugin is not connected. Nothing was "
    "done. Ask the user to look at Lightroom: it may be waiting for an answer in a dialog, "
    "or the plugin may be off (File > Plug-in Manager)."
)
CLOSED_AGAIN = (
    "Safelight opened Lightroom Classic, but it closed again. Nothing was done. Ask the "
    "user to open it."
)


def _run(*command: str) -> str | None:
    """The command's output, or None if it failed."""
    try:
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def parse_elapsed(text: str) -> float:
    """Seconds in the elapsed time `ps` prints: [[days-]hours:]minutes:seconds."""
    days, _, clock = text.strip().rpartition("-")
    seconds = 0
    for part in clock.split(":"):
        seconds = seconds * 60 + int(part)
    return float(int(days or 0) * 86400 + seconds)


def lightroom_age() -> float | None:
    """Seconds since Lightroom Classic was opened; None when it is not running."""
    pids = (_run("/usr/bin/pgrep", "-x", PROCESS) or "").split()
    if not pids:
        return None
    elapsed = _run("/bin/ps", "-o", "etime=", "-p", pids[0])
    try:
        return parse_elapsed(elapsed) if elapsed else None
    except ValueError:
        return STARTING_S  # running, for an unknown time


def open_lightroom() -> bool:
    """Opens it in the background. False if it is not installed."""
    return _run("/usr/bin/open", "-g", "-b", BUNDLE_ID) is not None


class LightroomOpener:
    def __init__(self, client: HubClient) -> None:
        self.client = client
        self._lock = asyncio.Lock()  # parallel tools: one opens, the others find it running

    def allowed(self) -> bool:
        """The plugin only knows the hub of the real home (tests use their own)."""
        return sys.platform == "darwin" and self.client.home == default_home()

    async def ensure(self, progress: Progress | None = None) -> str | None:
        """Opens Lightroom if it is closed and waits for its plugin.

        Returns what to tell the AI instead of running the tool, or None to run it: either
        Lightroom is connected, or Safelight may not or cannot open it, and the hub's own
        error says that it is closed.
        """
        if not self.allowed():
            return None
        try:
            return await self._ensure(progress)
        except HubUnavailable:
            return None  # the tool says so

    async def _connected(self) -> bool:
        return bool(((await self.client.status()).get("plugin") or {}).get("connected"))

    async def _ensure(self, progress: Progress | None) -> str | None:
        settings = (await self.client.status()).get("settings") or {}
        if not settings.get("open_lightroom"):  # turned off, or a hub without the setting
            return None
        started = time.monotonic()
        opened = False
        # Just after Lightroom quit, the hub may still count it as connected: believe it
        # only while Lightroom runs, or once the hub has seen it go.
        stale = False
        age: float | None = None
        wait = RECONNECT_WAIT_S
        while True:
            connected = await self._connected()
            async with self._lock:
                age = await asyncio.to_thread(lightroom_age)
                if age is None and not opened:
                    stale = connected
                    if not await asyncio.to_thread(open_lightroom):
                        return None
                    opened = True
            if not connected:
                stale = False
            waited = time.monotonic() - started
            if connected and not stale and age is not None:
                return READY if waited > LATE_S else None
            if opened or (age is not None and age < STARTING_S):
                wait = OPEN_WAIT_S
            if waited >= wait:
                break
            if progress is not None:
                await progress(waited, wait, "Waiting for Lightroom Classic to open")
            await asyncio.sleep(CHECK_EVERY_S)
        if age is None:
            return CLOSED_AGAIN
        return STARTING if opened or age < STARTING_S else NO_PLUGIN
