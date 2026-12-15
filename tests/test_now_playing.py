"""
Now playing: Jellyfin's sessions and Home Assistant's media players, as one list.

:license: MIT, see LICENSE for more details.
"""

import asyncio
from typing import Any

import pytest

from tests.conftest import MOVIE, MOVIE_RAW, USER_ID, FakeHomeAssistant, FakeJellyfin
from tests.test_live import receive, request
from uc_media_hub import homeassistant
from uc_media_hub.config import ConfigError, Settings


@pytest.fixture(autouse=True)
def quick_ha(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry Home Assistant slowly enough to see it disconnected, but within the test's time."""
    monkeypatch.setattr(homeassistant, "RETRY_SECONDS", (1,))


def session(position_seconds: int, paused: bool = False, user: str = USER_ID) -> dict[str, Any]:
    """A Jellyfin session of JellyELEC playing Arrival."""
    return {
        "Id": "s1",
        "UserId": user,
        "DeviceId": "jellyelec-1",
        "DeviceName": "JellyELEC",
        "Client": "JellyELEC",
        "NowPlayingItem": MOVIE_RAW,
        "PlayState": {"PositionTicks": position_seconds * 10_000_000, "IsPaused": paused},
    }


async def now_playing(socket: Any) -> list[dict[str, Any]]:
    return (await receive(socket, "event", "now_playing"))["data"]["sources"]


async def test_home_assistant_players_and_jellyfin_sessions(
    hub_with_ha: Any, fake_jellyfin: FakeJellyfin, fake_ha: FakeHomeAssistant
) -> None:
    await asyncio.wait_for(fake_ha.subscribed.wait(), 3)
    await asyncio.wait_for(fake_jellyfin.socket_open.wait(), 3)
    async with hub_with_ha.ws_connect("/api/v1/ws") as socket:
        await request(socket, 1, "subscribe", {"topics": ["now_playing", "hub"]})
        snapshot = await now_playing(socket)
        assert [source["source"] for source in snapshot] == ["media_player.batocera"], "idle players are left out"
        batocera = snapshot[0]
        assert batocera["title"] == "Super Metroid"
        assert batocera["subtitle"] == "snes", "the source wins over the app name"
        assert batocera["art"].startswith("http://") and batocera["art"].endswith("token=abc")
        hub = (await receive(socket, "event", "hub"))["data"]
        assert hub["home_assistant"] == {"configured": True, "connected": True, "error": None}

        jellyfin = fake_jellyfin.sockets[-1]
        await jellyfin.send_json({"MessageType": "Sessions", "Data": [session(600), session(5, user="someone-else")]})
        sources = await now_playing(socket)
        assert [source["name"] for source in sources] == ["JellyELEC", "Batocera"], "Jellyfin's first, others' left out"
        arrival = sources[0]
        assert arrival["origin"] == "jellyfin" and arrival["item_id"] == MOVIE
        assert arrival["title"] == "Arrival" and arrival["subtitle"] == "2016"
        assert arrival["art"] == f"/art/{MOVIE}/backdrop.jpg?tag=b1"
        assert arrival["poster"] == f"/art/{MOVIE}/poster.jpg?tag=p1"
        assert arrival["position"] == 600 and arrival["duration"] == 116 * 60 and arrival["state"] == "playing"

        # Ordinary progress isn't worth a message; a pause is.
        await jellyfin.send_json({"MessageType": "Sessions", "Data": [session(601)]})
        await jellyfin.send_json({"MessageType": "Sessions", "Data": [session(601, paused=True)]})
        assert (await now_playing(socket))[0]["state"] == "paused"
        # A seek is too.
        await jellyfin.send_json({"MessageType": "Sessions", "Data": [session(3000, paused=True)]})
        assert (await now_playing(socket))[0]["position"] == 3000

        # JellyELEC also shows in Home Assistant as a Kodi player: shown once, from Jellyfin.
        kodi = {"state": "playing", "attributes": {"friendly_name": "JellyELEC (Kodi)", "media_title": "Arrival"}}
        await fake_ha.change("media_player.jellyelec", kodi)
        await fake_ha.change("media_player.batocera", {"state": "off", "attributes": {"friendly_name": "Batocera"}})
        sources = await now_playing(socket)
        while [source["name"] for source in sources] != ["JellyELEC"]:
            sources = await now_playing(socket)

        # Playback stops: the session drops its item.
        await jellyfin.send_json({"MessageType": "Sessions", "Data": [session(0) | {"NowPlayingItem": None}]})
        sources = await now_playing(socket)
        assert [source["name"] for source in sources] == ["JellyELEC (Kodi)"], "the Kodi copy shows once Jellyfin stops"


async def test_losing_home_assistant_is_reported(hub_with_ha: Any, fake_ha: FakeHomeAssistant) -> None:
    await asyncio.wait_for(fake_ha.subscribed.wait(), 3)
    async with hub_with_ha.ws_connect("/api/v1/ws") as socket:
        await request(socket, 1, "subscribe", {"topics": ["now_playing", "hub"]})
        assert len(await now_playing(socket)) == 1
        await receive(socket, "event", "hub")
        await fake_ha.sockets[-1].close()
        seen: dict[str, Any] = {}
        while len(seen) < 2:
            event = await receive(socket, "event")
            seen.setdefault(event["topic"], event["data"])
        assert seen["now_playing"]["sources"] == [], "its players are forgotten, not left showing stale"
        assert seen["hub"]["home_assistant"]["connected"] is False
        assert "closed" in seen["hub"]["home_assistant"]["error"]


async def test_bad_ha_token_is_explained(
    aiohttp_server: Any, aiohttp_client: Any, fake_jellyfin: FakeJellyfin, fake_ha: FakeHomeAssistant, tmp_path: Any
) -> None:
    from uc_media_hub.api import create_app  # pylint: disable=import-outside-toplevel

    jellyfin = await aiohttp_server(fake_jellyfin.app())
    home_assistant = await aiohttp_server(fake_ha.app())
    settings = Settings(
        str(jellyfin.make_url("")).rstrip("/"),
        "test-key",
        "fattykidd",
        data_dir=tmp_path,
        ha_url=str(home_assistant.make_url("")).rstrip("/"),
        ha_token="wrong",
    )
    client = await aiohttp_client(create_app(settings))
    for _ in range(30):
        status = await (await client.get("/api/v1/status")).json()
        if status["home_assistant"]["error"]:
            break
        await asyncio.sleep(0.1)
    assert "refused the token" in status["home_assistant"]["error"]


def test_ha_settings() -> None:
    base = {"JELLYFIN_URL": "http://x", "JELLYFIN_API_KEY": "k", "JELLYFIN_USER": "u"}
    settings = Settings.from_env(
        base | {"HA_URL": "http://ha:8123/", "HA_TOKEN": "t", "HA_MEDIA_PLAYERS": "media_player.a, media_player.b"}
    )
    assert settings.ha_enabled and settings.ha_url == "http://ha:8123"
    assert settings.ha_media_players == ("media_player.a", "media_player.b")
    assert not Settings.from_env(base).ha_enabled
    with pytest.raises(ConfigError, match="both"):
        Settings.from_env(base | {"HA_URL": "http://ha:8123"})
