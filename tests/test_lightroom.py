"""Opening Lightroom Classic when a tool needs it, with a simulated Lightroom and hub."""

import asyncio

import pytest
from mcp import Client

from safelight import lightroom
from safelight.hub import Hub, HubServer
from safelight.hub_client import HubClient
from safelight.lightroom import LightroomOpener, parse_elapsed
from safelight.mcp_server import build_server

LIGHTROOM_AGE = lightroom.lightroom_age  # the real one

pytestmark = pytest.mark.anyio


class World(HubClient):
    """Lightroom's process, its plugin and the hub. Times are in checks (statuses)."""

    def __init__(self, home, monkeypatch):
        super().__init__(home)
        self.age = None  # None: closed
        self.installed = True
        self.setting = True
        self.connected = False
        self.last_poll = 0.5
        self.connects_in = None  # statuses after the opening
        self.opened = 0
        self.on_status = lambda: None
        monkeypatch.setattr(LightroomOpener, "allowed", lambda _: True)
        monkeypatch.setattr(lightroom, "lightroom_age", lambda: self.age)
        monkeypatch.setattr(lightroom, "open_lightroom", self.open)
        monkeypatch.setattr(lightroom, "CHECK_EVERY_S", 0.01)
        monkeypatch.setattr(lightroom, "OPEN_WAIT_S", 0.4)
        monkeypatch.setattr(lightroom, "RECONNECT_WAIT_S", 0.1)

    def open(self):
        self.opened += 1
        if self.installed:
            self.age = 0.0
        return self.installed

    async def status(self, **_):
        self.on_status()
        if self.opened and self.connects_in is not None:
            self.connects_in -= 1
            if self.connects_in <= 0:
                self.connected, self.last_poll = True, 0.0
        return {
            "hub": {"version": "test"},
            "plugin": {"connected": self.connected, "last_poll_s_ago": self.last_poll},
            "settings": {"open_lightroom": self.setting},
        }


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


async def test_opens_lightroom_once_and_waits_for_the_plugin(world):
    world.connects_in = 5
    opener = LightroomOpener(world)
    assert await asyncio.gather(*(opener.ensure() for _ in range(4))) == [None] * 4
    assert world.opened == 1


async def test_nothing_to_do_when_connected(world):
    world.age, world.connected = 5000.0, True
    assert await LightroomOpener(world).ensure() is None
    assert world.opened == 0


async def test_after_a_long_wait_the_tool_is_to_be_called_again(world, monkeypatch):
    monkeypatch.setattr(lightroom, "LATE_S", 0.0)
    world.connects_in = 5
    assert await LightroomOpener(world).ensure() == lightroom.READY


async def test_still_starting(world):
    assert await LightroomOpener(world).ensure() == lightroom.STARTING
    # Another relay finds the process young: starting too, whoever opened it.
    assert await LightroomOpener(world).ensure() == lightroom.STARTING
    assert world.opened == 1


async def test_open_without_the_plugin(world):
    world.age = 5000.0
    assert await LightroomOpener(world).ensure() == lightroom.NO_PLUGIN
    assert world.opened == 0


async def test_opens_again_when_lightroom_was_quitting(world):
    world.age, world.connects_in = 5000.0, 6
    checks = iter(range(100))

    def quits():
        if next(checks) == 3:
            world.age = None

    world.on_status = quits
    assert await LightroomOpener(world).ensure() is None
    assert world.opened == 1


async def test_an_earlier_lightroom_still_counted_as_connected_is_not_believed(world):
    world.connected, world.last_poll, world.connects_in = True, 5.0, 8
    opener = LightroomOpener(world)
    assert await asyncio.gather(*(opener.ensure() for _ in range(3))) == [None] * 3
    assert world.opened == 1 and world.connects_in <= 0


async def test_the_hub_is_believed_when_macos_does_not_say(world, monkeypatch):
    monkeypatch.setattr(lightroom, "_run", lambda *_: (None, ""))
    monkeypatch.setattr(lightroom, "lightroom_age", LIGHTROOM_AGE)
    world.connected = True
    assert await LightroomOpener(world).ensure() is None
    assert world.opened == 0


async def test_closed_again(world, monkeypatch):
    monkeypatch.setattr(lightroom, "open_lightroom", lambda: True)  # and never runs
    assert await LightroomOpener(world).ensure() == lightroom.CLOSED_AGAIN


@pytest.mark.parametrize("change", [{"setting": False}, {"installed": False}])
async def test_the_hub_answers_when_lightroom_cannot_be_opened(world, change):
    vars(world).update(change)
    assert await LightroomOpener(world).ensure() is None
    assert world.age is None


async def test_only_with_the_real_home(tmp_path, monkeypatch):
    monkeypatch.setattr(lightroom.sys, "platform", "darwin")
    monkeypatch.setattr(lightroom, "default_home", lambda: tmp_path)
    assert LightroomOpener(HubClient(tmp_path)).allowed()
    assert not LightroomOpener(HubClient(tmp_path / "other")).allowed()


async def test_status_does_not_open_lightroom_but_tools_do(world):
    async with Client(build_server(world)) as mcp:
        status = await mcp.call_tool("safelight_status", {})
        assert "Safelight opens it" in status.structured_content["lightroom"]["detail"]
        assert world.opened == 0
        result = await mcp.call_tool("get_photos", {})
        assert result.is_error and "still starting" in result.content[0].text
        assert world.opened == 1


def test_elapsed_time_of_a_process():
    assert parse_elapsed("   08:39\n") == 519
    assert parse_elapsed("01:02:03") == 3723
    assert parse_elapsed("2-01:00:00") == 176400


async def test_the_hub_notices_that_lightroom_quit(safelight_home):
    """A poll whose connection is closed no longer counts, nor receives commands."""
    hub = Hub(connected_grace_s=0.0)
    server = HubServer(safelight_home, port=0, hub=hub)
    task = asyncio.create_task(server.serve())
    try:
        while not (server.port and (safelight_home / "hub.json").exists()):
            await asyncio.sleep(0.02)
        body = b'{"protocol": 1, "wait_s": 20}'
        _, writer = await asyncio.open_connection("127.0.0.1", server.port)
        writer.write(
            b"POST /v1/plugin/poll HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n" % server.port
            + b"X-Safelight-Token: %s\r\n" % server.token.encode()
            + b"Content-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body)
            + body
        )
        await writer.drain()
        for _ in range(100):
            if hub.plugin_connected:
                break
            await asyncio.sleep(0.02)
        assert hub.plugin_connected
        writer.close()
        for _ in range(100):
            if not hub.plugin_connected:
                break
            await asyncio.sleep(0.02)
        assert not hub.plugin_connected
    finally:
        server.stop()
        await asyncio.wait_for(task, 5)


async def test_a_job_taken_by_a_poll_that_left_is_put_back():
    hub = Hub()
    job = hub.submit("photos.get", {}, client="tests")
    gone = asyncio.get_running_loop().create_future()
    gone.set_result(None)
    assert await hub.poll_while({}, 5.0, gone) is None
    answer = await hub.poll({}, 0.0)
    assert [command["id"] for command in answer["commands"]] == [job.id]
