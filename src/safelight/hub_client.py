"""Client used by the MCP relay and the CLI to talk to the hub, starting it if needed.

When no hub runs, the client opens the Safelight app, which runs the hub (the app is the
control post: settings, activity, approvals). If the app is not installed, or does not
bring a hub up within `APP_WAIT_S`, the client starts the hub on its own.

The MCP relay's client also opens Lightroom Classic when a command needs it (a setting,
on by default), and waits for the plugin to connect.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .paths import default_home, hub_config_path, hub_log_path, safelight_home
from .policy import policy_for
from .protocol import CLIENT_HEADER, DEFAULT_WAIT_S, TOKEN_HEADER, ErrorCode, JobState

APP_BUNDLE_ID = "io.github.chatelp.safelight"
APP_WAIT_S = 6.0  # an app launched cold takes about 2 s to bring its hub up
START_TIMEOUT_S = 12.0
LIGHTROOM_BUNDLE_ID = "com.adobe.LightroomClassicCC7"
LIGHTROOM_PROCESS = "Adobe Lightroom Classic"
# How long a command waits for Lightroom to open and its plugin to connect. AI clients
# often give up on a tool after 60 s; past this wait they are told to try again.
LIGHTROOM_WAIT_S = 40.0
# The same when Lightroom was already open: the plugin reconnects within seconds, or it
# is off, or a dialog is waiting for the user.
LIGHTROOM_RECONNECT_S = 10.0
LIGHTROOM_STARTING_S = 120.0  # after Safelight opened it, count it as still starting


class HubUnavailable(RuntimeError):
    """The hub is not running and could not be started."""


@dataclass(frozen=True)
class HubConfig:
    port: int
    token: str
    pid: int | None = None

    @classmethod
    def read(cls, path: Path) -> HubConfig | None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(port=int(data["port"]), token=str(data["token"]), pid=data.get("pid"))
        except (OSError, ValueError, KeyError, TypeError):
            return None


def _plugin_connected(status: dict[str, Any]) -> bool:
    return bool((status.get("plugin") or {}).get("connected"))


def unavailable(message: str) -> dict[str, Any]:
    return {
        "job_id": None,
        "state": JobState.FAILED,
        "error": {"code": ErrorCode.HUB_UNAVAILABLE, "message": message},
    }


def _succeeds(*command: str) -> bool:
    try:
        done = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


class HubClient:
    def __init__(
        self, home: Path | None = None, client_name: str = "cli", *, opens_lightroom: bool = False
    ) -> None:
        self.home = home or safelight_home()
        self.client_name = client_name
        # Only the MCP relay opens Lightroom: the app and the terminal have the user there.
        self.opens_lightroom = opens_lightroom
        self._lightroom_opened_at: float | None = None

    # -- low level -------------------------------------------------------------------

    def _request(
        self,
        config: HubConfig,
        method: str,
        path: str,
        body: Any = None,
        timeout: float = 5.0,
        client: str | None = None,
    ) -> dict[str, Any]:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{config.port}{path}",
            data=data,
            method=method,
            headers={
                TOKEN_HEADER: config.token,
                CLIENT_HEADER: client or self.client_name,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            try:
                return json.loads(exc.read())
            except ValueError:
                raise HubUnavailable(f"hub answered HTTP {exc.code}") from exc
        except (OSError, ValueError) as exc:
            raise HubUnavailable(str(exc)) from exc

    def _config(self) -> HubConfig | None:
        return HubConfig.read(hub_config_path(self.home))

    def _probe(self) -> tuple[str, dict[str, Any] | None]:
        """("ok", status) when a hub answers, ("busy", None) when one is listening but not
        ready (for example shutting down), ("down", None) when none is running."""
        config = self._config()
        if config is None:
            return "down", None
        try:
            status = self._request(config, "GET", "/v1/status", timeout=2.0)
        except HubUnavailable as exc:
            cause = exc.__cause__
            reason = cause.reason if isinstance(cause, urllib.error.URLError) else cause
            refused = isinstance(reason, ConnectionRefusedError)
            return ("down" if refused else "busy"), None
        hub = status.get("hub") if isinstance(status, dict) else None
        if not isinstance(hub, dict) or hub.get("shutting_down"):
            return "busy", None
        return "ok", status

    def _real_home(self) -> bool:
        """The app and the plugin know no other home (tests use their own)."""
        return sys.platform == "darwin" and self.home == default_home()

    def _app_allowed(self) -> bool:
        return self._real_home() and os.environ.get("SAFELIGHT_OPEN_APP", "1") != "0"

    def _open_app(self) -> bool:
        """Opens the Safelight app in the background. False if it is not installed."""
        return self._app_allowed() and _succeeds("/usr/bin/open", "-g", "-b", APP_BUNDLE_ID)

    def _lightroom_running(self) -> bool:
        return _succeeds("/usr/bin/pgrep", "-x", LIGHTROOM_PROCESS)

    def _open_lightroom(self) -> bool:
        """Opens Lightroom Classic in the background. False if it is not installed."""
        return _succeeds("/usr/bin/open", "-g", "-b", LIGHTROOM_BUNDLE_ID)

    def _spawn_hub(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        log = open(hub_log_path(self.home), "ab")  # noqa: SIM115 - handed to the child process
        env = dict(os.environ, SAFELIGHT_HOME=str(self.home))
        subprocess.Popen(
            [sys.executable, "-m", "safelight.cli", "hub", "--host", "relay"],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
        log.close()

    def _ensure_running_sync(self, start: bool, timeout: float) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        app_tried = spawned = False
        spawn_at: float | None = None  # when to stop waiting for the app
        while True:
            state, status = self._probe()
            if state == "ok" and status is not None:
                return status
            if state == "down" and not start:
                raise HubUnavailable("the Safelight hub is not running")
            if state == "down" and not app_tried:
                app_tried = True
                if self._open_app():
                    spawn_at = time.monotonic() + APP_WAIT_S
            if (
                state == "down"
                and not spawned
                and (spawn_at is None or time.monotonic() >= spawn_at)
            ):
                self._spawn_hub()
                spawned = True
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        raise HubUnavailable(
            f"the Safelight hub did not become ready; see {hub_log_path(self.home)} for details"
        )

    async def _call_hub(
        self,
        method: str,
        path: str,
        body: Any = None,
        timeout: float = 5.0,
        client: str | None = None,
    ) -> dict[str, Any]:
        """Make sure the hub runs, then send one request. Raises HubUnavailable."""
        await self.status()
        config = self._config()
        if config is None:
            raise HubUnavailable("hub.json disappeared")
        return await asyncio.to_thread(self._request, config, method, path, body, timeout, client)

    async def _ensure_lightroom(
        self, command: str, params: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Opens Lightroom Classic if a command needs it, and waits for its plugin.

        Returns the answer to give when it did not connect; None to go on (it is
        connected, or the hub is to answer: its own message says Lightroom is closed).
        """
        if not self.opens_lightroom or not self._real_home():
            return None
        status = await self.status()
        settings = status.get("settings") or {}
        if (
            _plugin_connected(status)
            or not settings.get("open_lightroom", False)  # an older hub: no such setting
            or (settings.get("read_only") and policy_for(command, params=params).mutating)
        ):
            return None
        running = await asyncio.to_thread(self._lightroom_running)
        if not running:
            if not await asyncio.to_thread(self._open_lightroom):
                return None
            self._lightroom_opened_at = time.monotonic()
        opened_at = self._lightroom_opened_at
        starting = opened_at is not None and time.monotonic() - opened_at < LIGHTROOM_STARTING_S
        deadline = time.monotonic() + (LIGHTROOM_WAIT_S if starting else LIGHTROOM_RECONNECT_S)
        while time.monotonic() < deadline:
            if _plugin_connected(await self.status()):
                return None
            await asyncio.sleep(0.5)
        if starting:
            message = (
                "Safelight opened Lightroom Classic, which is still starting. Nothing was "
                "done. Try again in a few seconds; if it still does not connect, ask the "
                "user to look at Lightroom: it may be waiting for an answer in a dialog."
            )
        else:
            message = (
                "Lightroom Classic is open, but the Safelight plugin is not connected. "
                "Nothing was done. Ask the user to look at Lightroom: it may be waiting for "
                "an answer in a dialog, or the plugin may be off (File > Plug-in Manager)."
            )
        return {
            "job_id": None,
            "state": JobState.FAILED,
            "error": {"code": ErrorCode.LIGHTROOM_NOT_CONNECTED, "message": message},
        }

    # -- public async API ---------------------------------------------------------------

    async def status(
        self, *, start: bool = True, timeout: float = START_TIMEOUT_S
    ) -> dict[str, Any]:
        """Hub status, starting the hub first if needed. Raises HubUnavailable."""
        return await asyncio.to_thread(self._ensure_running_sync, start, timeout)

    async def run(
        self,
        command: str,
        params: dict[str, Any] | None = None,
        *,
        wait_s: float = DEFAULT_WAIT_S,
        confirm: str | None = None,
        client: str | None = None,
    ) -> dict[str, Any]:
        """Run a Lightroom command through the hub.

        Returns the job response: `state` is succeeded, failed, cancelled, running (poll
        with `job`) or confirmation_required. Never raises for hub problems.
        """
        body: dict[str, Any] = {"command": command, "params": params or {}, "wait_s": wait_s}
        if confirm:
            body["confirm"] = confirm
        try:
            not_ready = await self._ensure_lightroom(command, params)
            if not_ready is not None:
                return not_ready
            return await self._call_hub("POST", "/v1/rpc", body, wait_s + 40.0, client)
        except HubUnavailable as exc:
            return unavailable(str(exc))

    async def job(self, job_id: str, wait_s: float = 0.0) -> dict[str, Any]:
        query = urllib.parse.urlencode({"wait_s": wait_s})
        path = f"/v1/jobs/{urllib.parse.quote(job_id)}?{query}"
        try:
            return await self._call_hub("GET", path, timeout=wait_s + 10.0)
        except HubUnavailable as exc:
            return unavailable(str(exc))

    async def cancel(self, job_id: str) -> dict[str, Any]:
        try:
            return await self._call_hub("POST", f"/v1/jobs/{urllib.parse.quote(job_id)}/cancel")
        except HubUnavailable as exc:
            return unavailable(str(exc))

    async def jobs(self) -> dict[str, Any]:
        return await self._call_hub("GET", "/v1/jobs")

    async def activity(self, after: int = 0) -> dict[str, Any]:
        return await self._call_hub("GET", f"/v1/activity?after={int(after)}")

    async def approval(self, approval_id: str, wait_s: float = 0.0) -> dict[str, Any]:
        """The app's answer to a confirmation: pending, approved, declined, withdrawn."""
        query = urllib.parse.urlencode({"wait_s": wait_s})
        path = f"/v1/approvals/{urllib.parse.quote(approval_id)}?{query}"
        return await self._call_hub("GET", path, timeout=wait_s + 10.0)

    async def decide(self, approval_id: str, decision: str) -> dict[str, Any]:
        path = f"/v1/approvals/{urllib.parse.quote(approval_id)}"
        return await self._call_hub("POST", path, {"decision": decision})

    async def review(
        self, add: list[dict[str, Any]] | None = None, done: list[str] | None = None
    ) -> dict[str, Any]:
        """Photos to check in the app: add some, mark some done, or list them."""
        if add or done:
            return await self._call_hub(
                "POST", "/v1/review", {"add": add or [], "done": done or []}
            )
        return await self._call_hub("GET", "/v1/review")

    async def settings(self, changes: dict[str, Any] | None = None) -> dict[str, Any]:
        if changes:
            return await self._call_hub("PUT", "/v1/settings", changes)
        return await self._call_hub("GET", "/v1/settings")
