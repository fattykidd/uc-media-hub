"""
A fake Jellyfin server for the tests, answering the routes the hub uses.

:license: MIT, see LICENSE for more details.
"""

# pytest passes fixtures in by the name they are defined under.
# pylint: disable=redefined-outer-name

from pathlib import Path
from typing import Any

import pytest
from aiohttp import web

from uc_media_hub.api import create_app
from uc_media_hub.config import Settings

API_KEY = "test-key"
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
            ]
        )
        return app

    @web.middleware
    async def _check_key(self, request: web.Request, handler: Any) -> web.StreamResponse:
        self.requests.append((request.path, dict(request.query)))
        if request.path != "/System/Info/Public" and request.headers.get("Authorization") != (
            f'MediaBrowser Token="{API_KEY}"'
        ):
            raise web.HTTPUnauthorized()
        return await handler(request)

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
async def hub(aiohttp_client: Any, aiohttp_server: Any, fake_jellyfin: FakeJellyfin, tmp_path: Path) -> Any:
    """A hub pointed at the fake Jellyfin, with its art cache in a temporary folder."""
    server = await aiohttp_server(fake_jellyfin.app())
    settings = Settings(
        jellyfin_url=str(server.make_url("")).rstrip("/"),
        jellyfin_api_key=API_KEY,
        jellyfin_user="fattykidd",
        data_dir=tmp_path,
    )
    return await aiohttp_client(create_app(settings))
