"""
The hub's API, checked against the fake Jellyfin in conftest.py.

:license: MIT, see LICENSE for more details.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import EPISODE, JPEG, MOVIE, MOVIES, SERIES, SHOWS, FakeJellyfin
from uc_media_hub.api import CLIENT, create_app
from uc_media_hub.config import ConfigError, Settings


async def test_status_reports_server_and_sign_in(hub: Any) -> None:
    body = await (await hub.get("/api/v1/status")).json()
    assert body["jellyfin"] | {"url": None, "live": None, "live_error": None} == {
        "url": None,
        "live": None,
        "live_error": None,
        "reachable": True,
        "signed_in": True,
        "name": "media-server",
        "version": "10.11.4",
    }


async def test_libraries(hub: Any) -> None:
    body = await (await hub.get("/api/v1/libraries")).json()
    assert body["libraries"] == [
        {"id": MOVIES, "name": "Movies", "kind": "movies", "art": f"/art/{MOVIES}/still.jpg?tag=v1"},
        {"id": SHOWS, "name": "Shows", "kind": "shows", "art": None},
    ]


async def test_movie_wall_asks_for_movies_only(hub: Any, fake_jellyfin: FakeJellyfin) -> None:
    body = await (await hub.get(f"/api/v1/libraries/{MOVIES}/items?sort=added&limit=500")).json()
    assert body["total"] == 1
    movie = body["items"][0]
    assert movie["name"] == "Arrival"
    assert movie["runtime"] == 116
    assert movie["score"] == 7.9
    assert movie["progress"] == 42
    assert movie["poster"] == f"/art/{MOVIE}/poster.jpg?tag=p1"
    assert movie["backdrop"] == f"/art/{MOVIE}/backdrop.jpg?tag=b1"

    _, query = next(request for request in fake_jellyfin.requests if request[0] == "/Items")
    assert query["includeItemTypes"] == "Movie"
    assert query["recursive"] == "true"
    assert query["sortBy"].startswith("DateCreated")
    assert query["limit"] == "200", "the page size is capped"


async def test_episode_uses_its_show_poster(hub: Any) -> None:
    body = await (await hub.get("/api/v1/continue")).json()
    episode = body["items"][0]
    assert episode["kind"] == "episode"
    assert episode["subtitle"] == "Severance · S2 E4"
    assert episode["poster"] == f"/art/{SERIES}/poster.jpg?tag=p2"
    assert episode["still"] == f"/art/{EPISODE}/still.jpg?tag=s3"
    assert episode["backdrop"] == f"/art/{SERIES}/backdrop.jpg?tag=b2"


async def test_series_children_and_unwatched_count(hub: Any) -> None:
    shows = await (await hub.get(f"/api/v1/libraries/{SHOWS}/items")).json()
    assert shows["items"][0]["unplayed"] == 3
    episodes = await (await hub.get(f"/api/v1/items/{SERIES}/children")).json()
    assert [item["name"] for item in episodes["items"]] == ["Woe's Hollow"]


async def test_item_detail(hub: Any) -> None:
    body = await (await hub.get(f"/api/v1/items/{MOVIE}")).json()
    assert body["tagline"] == "Why are they here?"
    assert body["genres"] == ["Drama", "Science Fiction"]
    assert body["video"] == "4K HEVC Dolby Vision Profile 8"
    assert body["audio"] == "TrueHD Atmos 7.1", "the default audio track wins"
    assert body["versions"] == 2


async def test_unknown_item_is_404_json(hub: Any) -> None:
    unknown = "0" * 32
    response = await hub.get(f"/api/v1/items/{unknown}")
    assert response.status == 404
    assert "error" in await response.json()


async def test_bad_ids_and_sort_are_refused(hub: Any) -> None:
    assert (await hub.get("/api/v1/items/not-an-id")).status == 400
    assert (await hub.get(f"/api/v1/libraries/{MOVIES}/items?sort=random")).status == 400
    assert (await hub.get(f"/art/{MOVIE}/huge.jpg?tag=p1")).status == 404
    assert (await hub.get(f"/art/{MOVIE}/poster.jpg?tag=../../etc")).status == 404


async def test_art_is_cached_and_shared(hub: Any, fake_jellyfin: FakeJellyfin, tmp_path: Path) -> None:
    url = f"/art/{MOVIE}/poster.jpg?tag=p1"
    responses = await asyncio.gather(*(hub.get(url) for _ in range(5)))
    assert [r.status for r in responses] == [200] * 5
    assert {await r.read() for r in responses} == {JPEG}
    assert "immutable" in responses[0].headers["Cache-Control"]
    assert fake_jellyfin.image_requests == 1, "five requests at once share one fetch"

    assert (await hub.get(url)).status == 200
    assert fake_jellyfin.image_requests == 1, "later requests come from the disk"
    assert list((tmp_path / "art").rglob("*.jpg")) == [tmp_path / "art" / "dd" / f"{MOVIE}-poster-p1.jpg"]


async def test_missing_art_is_404(hub: Any) -> None:
    assert (await hub.get(f"/art/{SHOWS}/still.jpg?tag=v9")).status == 404


async def test_wrong_api_key_is_explained(hub: Any) -> None:
    hub.app[CLIENT]._headers = {"Authorization": 'MediaBrowser Token="wrong"'}  # pylint: disable=protected-access
    response = await hub.get("/api/v1/libraries")
    assert response.status == 502
    assert "API key" in (await response.json())["error"]


async def test_unknown_user_is_explained(aiohttp_server: Any, aiohttp_client: Any, fake_jellyfin: FakeJellyfin) -> None:
    server = await aiohttp_server(fake_jellyfin.app())
    settings = Settings(str(server.make_url("")).rstrip("/"), "test-key", "nobody")
    client = await aiohttp_client(create_app(settings))
    response = await client.get("/api/v1/libraries")
    assert response.status == 404
    assert "Fattykidd" in (await response.json())["error"]


async def test_jellyfin_down_is_503(aiohttp_client: Any, tmp_path: Path) -> None:
    settings = Settings("http://127.0.0.1:9", "key", "user", data_dir=tmp_path)
    client = await aiohttp_client(create_app(settings))
    assert (await client.get("/api/v1/libraries")).status == 503
    status = await (await client.get("/api/v1/status")).json()
    assert status["jellyfin"]["reachable"] is False
    assert (await client.get("/api/v1/health")).status == 200


async def test_test_page_is_served(hub: Any) -> None:
    assert "uc-media-hub" in await (await hub.get("/")).text()
    assert (await hub.get("/static/app.js")).status == 200


@pytest.mark.parametrize(
    ("env", "problem"),
    [
        ({}, "Missing settings: JELLYFIN_URL, JELLYFIN_API_KEY, JELLYFIN_USER"),
        ({"JELLYFIN_URL": "media-server:8096", "JELLYFIN_API_KEY": "k", "JELLYFIN_USER": "u"}, "http://"),
        ({"JELLYFIN_URL": "http://x", "JELLYFIN_API_KEY": "k", "JELLYFIN_USER": "u", "HUB_PORT": "abc"}, "number"),
    ],
)
def test_settings_are_checked(env: dict[str, str], problem: str) -> None:
    with pytest.raises(ConfigError, match=problem):
        Settings.from_env(env)


def test_settings_defaults() -> None:
    settings = Settings.from_env({"JELLYFIN_URL": "http://x:8096/", "JELLYFIN_API_KEY": "k", "JELLYFIN_USER": "u"})
    assert settings.jellyfin_url == "http://x:8096"
    assert settings.port == 9200
