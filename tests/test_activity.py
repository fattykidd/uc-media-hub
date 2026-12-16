"""
Activities from the Remote's Core API, checked against a fake Remote.

:license: MIT, see LICENSE for more details.
"""

# pytest passes fixtures in by the name they are defined under.
# pylint: disable=redefined-outer-name

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from tests.conftest import API_KEY, FakeJellyfin
from tests.test_live import receive, request
from uc_media_hub import remote
from uc_media_hub.api import create_app
from uc_media_hub.config import Settings

PIN = "1234"


class FakeRemote:
    """Answers the Core API routes the hub uses: API keys, activities and the WebSocket."""

    def __init__(self) -> None:
        self.keys: list[dict[str, Any]] = [{"key_id": "old", "name": "uc-media-hub"}, {"key_id": "k2", "name": "other"}]
        self.deleted: list[str] = []
        self.valid_key = "fresh-key"
        self.activities = [
            {"entity_id": "uc.main.movie", "name": {"en": "Watch a movie"}, "attributes": {"state": "OFF"}},
            {"entity_id": "uc.main.games", "name": {"en": "Play games"}, "attributes": {"state": "ON"}},
        ]
        self.sockets: list[web.WebSocketResponse] = []
        self.received: list[dict[str, Any]] = []
        self.connected = asyncio.Event()

    def app(self) -> web.Application:
        app = web.Application()
        app.add_routes(
            [
                web.get("/api/auth/api_keys", self.list_keys),
                web.delete("/api/auth/api_keys/{key_id}", self.delete_key),
                web.post("/api/auth/api_keys", self.create_key),
                web.get("/api/activities", self.list_activities),
                web.get("/ws", self.socket),
            ]
        )
        return app

    @staticmethod
    def _check_pin(request: web.Request) -> None:
        expected = "Basic " + base64.b64encode(f"web-configurator:{PIN}".encode()).decode()
        if request.headers.get("Authorization") != expected:
            raise web.HTTPUnauthorized()

    async def list_keys(self, request: web.Request) -> web.Response:
        self._check_pin(request)
        return web.json_response(self.keys)

    async def delete_key(self, request: web.Request) -> web.Response:
        self._check_pin(request)
        self.deleted.append(request.match_info["key_id"])
        return web.Response(status=204)

    async def create_key(self, request: web.Request) -> web.Response:
        self._check_pin(request)
        body = await request.json()
        assert body["name"] == "uc-media-hub" and body["scopes"]
        return web.json_response({"name": body["name"], "api_key": self.valid_key, "active": True}, status=201)

    async def list_activities(self, request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {self.valid_key}":
            raise web.HTTPUnauthorized()
        return web.json_response(self.activities)

    async def socket(self, request: web.Request) -> web.WebSocketResponse:
        if request.headers.get("API-KEY") != self.valid_key:
            raise web.HTTPUnauthorized()
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        self.sockets.append(socket)
        self.connected.set()
        async for message in socket:
            self.received.append(json.loads(message.data))
        return socket

    async def change_whole(self, entity_id: str, state: str) -> None:
        """Change an activity's state and send its full definition, as the Remote does after a correction."""
        activity = next(a for a in self.activities if a["entity_id"] == entity_id)
        activity["attributes"] = {"state": state}
        await self.sockets[-1].send_json(
            {
                "kind": "event",
                "msg": "entity_change",
                "cat": "ENTITY",
                "msg_data": {
                    "event_type": "CHANGE",
                    "entity_type": "activity",
                    "entity_id": entity_id,
                    "new_state": activity,
                },
            }
        )

    async def change(self, entity_id: str, state: str) -> None:
        await self.sockets[-1].send_json(
            {
                "kind": "event",
                "msg": "entity_change",
                "cat": "ENTITY",
                "msg_data": {
                    "event_type": "CHANGE",
                    "entity_type": "activity",
                    "entity_id": entity_id,
                    "new_state": {"attributes": {"state": state}},
                },
            }
        )


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote, "RETRY_SECONDS", (0.5,))


@pytest.fixture
def fake_remote() -> FakeRemote:
    return FakeRemote()


async def make_hub(fixtures: tuple[Any, Any, FakeJellyfin, FakeRemote, Path], pin: str) -> Any:
    """A hub pointed at the fake Jellyfin and the fake Remote, signing in with the given PIN."""
    server, client, jellyfin, fake, data = fixtures
    jellyfin_server = await server(jellyfin.app())
    remote_server = await server(fake.app())
    settings = Settings(
        jellyfin_url=str(jellyfin_server.make_url("")).rstrip("/"),
        jellyfin_api_key=API_KEY,
        jellyfin_user="fattykidd",
        data_dir=data,
        remote_host=f"{remote_server.host}:{remote_server.port}",
        remote_pin=pin,
    )
    return await client(create_app(settings))


async def test_activities_follow_the_remote(
    aiohttp_server: Any, aiohttp_client: Any, fake_jellyfin: FakeJellyfin, fake_remote: FakeRemote, tmp_path: Path
) -> None:
    hub = await make_hub((aiohttp_server, aiohttp_client, fake_jellyfin, fake_remote, tmp_path), PIN)
    await asyncio.wait_for(fake_remote.connected.wait(), 3)
    assert fake_remote.deleted == ["old"], "the hub replaces its own old key and leaves others alone"
    assert json.loads((tmp_path / "remote-session.json").read_text()) == {"api_key": "fresh-key"}

    async with hub.ws_connect("/api/v1/ws") as socket:
        await request(socket, 1, "subscribe", {"topics": ["activity"]})
        snapshot = (await receive(socket, "event", "activity"))["data"]
        assert [a["name"] for a in snapshot["current"]] == ["Play games"]
        assert [a["name"] for a in snapshot["activities"]] == ["Play games", "Watch a movie"]
        assert snapshot["remote"]["connected"] is True

        await fake_remote.change("uc.main.movie", "ON")
        await fake_remote.change("uc.main.games", "OFF")
        data = (await receive(socket, "event", "activity"))["data"]
        while [a["id"] for a in data["current"]] != ["uc.main.movie"]:
            data = (await receive(socket, "event", "activity"))["data"]

        # The Remote goes to sleep: the last known activities stay, marked as not current.
        await fake_remote.sockets[-1].close()
        data = (await receive(socket, "event", "activity"))["data"]
        assert data["remote"]["connected"] is False and "asleep" in data["remote"]["error"]
        assert [a["id"] for a in data["current"]] == ["uc.main.movie"]

        # It wakes: the hub reconnects by itself.
        fake_remote.connected.clear()
        await asyncio.wait_for(fake_remote.connected.wait(), 3)
        data = (await receive(socket, "event", "activity"))["data"]
        assert data["remote"]["connected"] is True


async def test_wrong_pin_is_explained(
    aiohttp_server: Any, aiohttp_client: Any, fake_jellyfin: FakeJellyfin, fake_remote: FakeRemote, tmp_path: Path
) -> None:
    hub = await make_hub((aiohttp_server, aiohttp_client, fake_jellyfin, fake_remote, tmp_path), "9999")
    for _ in range(30):
        status = await (await hub.get("/api/v1/status")).json()
        if status["remote"]["error"]:
            break
        await asyncio.sleep(0.1)
    assert "refused the PIN" in status["remote"]["error"]


async def test_no_remote_means_an_empty_topic(hub: Any) -> None:
    async with hub.ws_connect("/api/v1/ws") as socket:
        await request(socket, 1, "subscribe", {"topics": ["activity"]})
        data = (await receive(socket, "event", "activity"))["data"]
        assert data["current"] == [] and data["remote"]["configured"] is False
