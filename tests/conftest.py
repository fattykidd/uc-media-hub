"""
A fake Jellyfin server for the tests, answering the routes the hub uses.

:license: MIT, see LICENSE for more details.
"""

# pytest passes fixtures in by the name they are defined under.
# pylint: disable=redefined-outer-name

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from uc_media_hub.api import create_app
from uc_media_hub.config import Settings

API_KEY = "test-key"
USER_TOKEN = "user-token"
DEVICE_PATHS = ("/System/Info/Public", "/QuickConnect/Initiate", "/Users/AuthenticateWithQuickConnect", "/socket")
USER_ID = "a" * 32
MOVIES = "b" * 32
SHOWS = "c" * 32
MOVIE = "d" * 32
SERIES = "e" * 32
EPISODE = "f" * 32
JPEG = b"\xff\xd8\xff\xe0fake-jpeg"

MOVIE_RAW: dict[str, Any] = {
    "Id": MOVIE,
    "Name": "Arrival",
    "Type": "Movie",
    "ProductionYear": 2016,
    "RunTimeTicks": 116 * 600_000_000,
    "OfficialRating": "PG-13",
    "CommunityRating": 7.93,
    "ImageTags": {"Primary": "p1"},
    "BackdropImageTags": ["b1"],
    "UserData": {"Played": False, "PlayedPercentage": 42.4},
}
SERIES_RAW: dict[str, Any] = {
    "Id": SERIES,
    "Name": "Severance",
    "Type": "Series",
    "ProductionYear": 2022,
    "ImageTags": {"Primary": "p2"},
    "BackdropImageTags": [],
    "UserData": {"Played": False, "UnplayedItemCount": 3},
}
EPISODE_RAW: dict[str, Any] = {
    "Id": EPISODE,
    "Name": "Woe's Hollow",
    "Type": "Episode",
    "SeriesId": SERIES,
    "SeriesName": "Severance",
    "SeriesPrimaryImageTag": "p2",
    "ParentIndexNumber": 2,
    "IndexNumber": 4,
    "ImageTags": {"Primary": "s3"},
    "ParentBackdropItemId": SERIES,
    "ParentBackdropImageTags": ["b2"],
    "UserData": {"PlayedPercentage": 10},
}


class FakeJellyfin:
    """Records what the hub asked for, and answers like Jellyfin would."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.image_requests = 0
        self.quick_connect_enabled = True
        self.approved: list[tuple[str, str]] = []
        self.valid_tokens = {USER_TOKEN}
        self.sockets: list[web.WebSocketResponse] = []
        self.socket_headers: list[str] = []
        self.keep_alives = 0
        self.socket_open = asyncio.Event()

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._check_key])
        app.add_routes(
            [
                web.get("/System/Info/Public", self.info),
                web.get("/Users", self.users),
                web.get("/UserViews", self.views),
                web.get("/Items", self.items),
                web.get("/UserItems/Resume", self.resume),
                web.get("/Items/Latest", self.latest),
                web.get("/Items/{item_id}/Images/{image_type}", self.image),
                web.get("/Items/{item_id}", self.item),
                web.post("/QuickConnect/Initiate", self.qc_initiate),
                web.post("/QuickConnect/Authorize", self.qc_authorize),
                web.post("/Users/AuthenticateWithQuickConnect", self.qc_authenticate),
                web.get("/socket", self.socket),
            ]
        )
        return app

    @web.middleware
    async def _check_key(self, request: web.Request, handler: Any) -> web.StreamResponse:
        self.requests.append((request.path, dict(request.query)))
        if request.path not in DEVICE_PATHS and request.headers.get("Authorization") != (
            f'MediaBrowser Token="{API_KEY}"'
        ):
            raise web.HTTPUnauthorized()
        return await handler(request)

    async def qc_initiate(self, request: web.Request) -> web.Response:
        assert 'DeviceId="' in request.headers["Authorization"]
        if not self.quick_connect_enabled:
            raise web.HTTPUnauthorized(text="Quick connect is disabled")
        return web.json_response({"Secret": "s3cret", "Code": "123456", "Authenticated": False})

    async def qc_authorize(self, request: web.Request) -> web.Response:
        self.approved.append((request.query["code"], request.query["userId"]))
        return web.json_response(True)

    async def qc_authenticate(self, request: web.Request) -> web.Response:
        assert (await request.json()) == {"Secret": "s3cret"}
        assert self.approved, "authenticating before the code was approved"
        return web.json_response({"AccessToken": USER_TOKEN, "User": {"Id": USER_ID}})

    async def socket(self, request: web.Request) -> web.WebSocketResponse:
        header = request.headers.get("Authorization", "")
        self.socket_headers.append(header)
        if not any(f'Token="{token}"' in header for token in self.valid_tokens):
            raise web.HTTPUnauthorized()
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        self.sockets.append(socket)
        await socket.send_json({"MessageType": "ForceKeepAlive", "Data": 60})
        self.socket_open.set()
        async for message in socket:
            if json.loads(message.data).get("MessageType") == "KeepAlive":
                self.keep_alives += 1
        return socket

    async def info(self, _: web.Request) -> web.Response:
        return web.json_response({"ServerName": "media-server", "Version": "10.11.4"})

    async def users(self, _: web.Request) -> web.Response:
        return web.json_response([{"Name": "Admin", "Id": "9" * 32}, {"Name": "Fattykidd", "Id": USER_ID}])

    async def views(self, request: web.Request) -> web.Response:
        assert request.query["userId"] == USER_ID
        return web.json_response(
            {
                "Items": [
                    {"Id": MOVIES, "Name": "Movies", "CollectionType": "movies", "ImageTags": {"Primary": "v1"}},
                    {"Id": SHOWS, "Name": "Shows", "CollectionType": "tvshows", "ImageTags": {}},
                ]
            }
        )

    async def items(self, request: web.Request) -> web.Response:
        parent = request.query["parentId"]
        if parent == MOVIES:
            found = [MOVIE_RAW]
        elif parent == SHOWS:
            found = [SERIES_RAW]
        elif parent == SERIES:
            found = [EPISODE_RAW]
        else:
            found = []
        start = int(request.query.get("startIndex", 0))
        return web.json_response({"Items": found[start:], "TotalRecordCount": len(found)})

    async def resume(self, _: web.Request) -> web.Response:
        return web.json_response({"Items": [EPISODE_RAW, MOVIE_RAW]})

    async def latest(self, _: web.Request) -> web.Response:
        return web.json_response([MOVIE_RAW])

    async def item(self, request: web.Request) -> web.Response:
        if request.match_info["item_id"] != MOVIE:
            raise web.HTTPNotFound()
        return web.json_response(
            MOVIE_RAW
            | {
                "Overview": "A linguist is recruited when aliens land.",
                "Taglines": ["Why are they here?"],
                "Genres": ["Drama", "Science Fiction"],
                "MediaSources": [{}, {}],
                "MediaStreams": [
                    {"Type": "Video", "DisplayTitle": "4K HEVC Dolby Vision Profile 8"},
                    {"Type": "Audio", "DisplayTitle": "AC3 5.1"},
                    {"Type": "Audio", "DisplayTitle": "TrueHD Atmos 7.1", "IsDefault": True},
                ],
            }
        )

    async def image(self, request: web.Request) -> web.Response:
        self.image_requests += 1
        if request.match_info["item_id"] == SHOWS:
            raise web.HTTPNotFound()
        assert request.query["format"] == "Jpg"
        return web.Response(body=JPEG, content_type="image/jpeg")


@pytest.fixture
def fake_jellyfin() -> FakeJellyfin:
    return FakeJellyfin()


@pytest.fixture
async def hub(aiohttp_server: Any, aiohttp_client: Any, fake_jellyfin: FakeJellyfin, tmp_path: Path) -> Any:
    """A hub pointed at the fake Jellyfin, with its art cache in a temporary folder."""
    server = await aiohttp_server(fake_jellyfin.app())
    settings = Settings(
        jellyfin_url=str(server.make_url("")).rstrip("/"),
        jellyfin_api_key=API_KEY,
        jellyfin_user="fattykidd",
        data_dir=tmp_path,
    )
    return await aiohttp_client(create_app(settings))
