"""
The hub's web API: what the Remote (and the test page) asks for.

All JSON lives under /api/v1, so later versions can change shape without
breaking a Remote still on the old one. Pictures live under /art.

:license: MIT, see LICENSE for more details.
"""

import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

from uc_media_hub import __version__
from uc_media_hub.activities import ActivityFile
from uc_media_hub.art import ArtCache
from uc_media_hub.config import Settings
from uc_media_hub.events import EventBus
from uc_media_hub.homeassistant import HomeAssistant
from uc_media_hub.jellyfin import SORTS, JellyfinClient, JellyfinError
from uc_media_hub.live import JellyfinLive, SessionStore
from uc_media_hub.nowplaying import NowPlaying
from uc_media_hub.remote import Remote
from uc_media_hub.runner import ActivityRunner
from uc_media_hub.status import HubStatus
from uc_media_hub.ws import websocket

_LOG = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "web"
MAX_PAGE = 200
"""The most items one request returns; longer lists are paged."""

ART_CACHE_SECONDS = 365 * 24 * 3600
"""A picture's link changes with its artwork, so the Remote may keep a copy for good."""

_ID = re.compile(r"^[0-9a-fA-F-]{32,36}$")

CLIENT = web.AppKey("client", JellyfinClient)
ART = web.AppKey("art", ArtCache)
SETTINGS = web.AppKey("settings", Settings)
BUS = web.AppKey("bus", EventBus)
STATUS = web.AppKey("status", HubStatus)
HOME_ASSISTANT = web.AppKey("home_assistant", HomeAssistant)
RUNNER = web.AppKey("runner", ActivityRunner)

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def create_app(settings: Settings) -> web.Application:
    """Build the hub's web app."""
    app = web.Application(middlewares=[_errors_as_json])
    app[SETTINGS] = settings
    app[BUS] = EventBus()
    app[STATUS] = HubStatus(app[BUS], settings.ha_enabled, settings.remote_enabled)
    app[RUNNER] = ActivityRunner(ActivityFile(settings.data_dir), app[BUS], lambda: _ha_states(app))
    app.cleanup_ctx.append(_jellyfin_session)
    app.add_routes(
        [
            web.get("/api/v1/health", health),
            web.get("/api/v1/ws", live_connection),
            web.get("/api/v1/status", status),
            web.get("/api/v1/libraries", libraries),
            web.get("/api/v1/libraries/{library_id}/items", library_items),
            web.get("/api/v1/libraries/{library_id}/latest", latest),
            web.get("/api/v1/continue", continue_watching),
            web.get("/api/v1/items/{item_id}", item),
            web.get("/api/v1/items/{item_id}/children", children),
            web.get("/api/v1/activities", activities),
            web.post("/api/v1/activities/{activity_id}/{action:start|off}", run_activity),
            web.get("/art/{item_id}/{preset}.jpg", art),
            web.get("/", index),
            web.static("/static", WEB_DIR),
        ]
    )
    return app


async def _jellyfin_session(app: web.Application) -> AsyncIterator[None]:
    """Open the connections to Jellyfin and Home Assistant, and follow their updates, for the hub's lifetime."""
    settings, hub_status = app[SETTINGS], app[STATUS]
    store = SessionStore(settings.data_dir)
    now_playing = NowPlaying(app[BUS], settings.ha_url, settings.ha_media_players)
    async with aiohttp.ClientSession() as session:
        client = JellyfinClient(settings, session, store.device_id)
        app[CLIENT] = client
        app[ART] = ArtCache(client, settings.data_dir)
        following = [asyncio.create_task(JellyfinLive(client, app[BUS], store, hub_status, now_playing).run())]
        if settings.ha_enabled:

            def on_ha_status(ha_status: dict[str, Any]) -> None:
                hub_status.set_home_assistant(**ha_status)
                if not ha_status["connected"]:
                    now_playing.clear_ha()

            app[HOME_ASSISTANT] = HomeAssistant(
                settings.ha_url, settings.ha_token, session, now_playing.update_ha, on_ha_status
            )
            following.append(asyncio.create_task(app[HOME_ASSISTANT].run()))
        following += _follow_remote(app, session)
        following.append(asyncio.create_task(app[RUNNER].watch_file()))
        yield
        for task in following:
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.gather(*following)


def _follow_remote(app: web.Application, session: aiohttp.ClientSession) -> list[asyncio.Task[None]]:
    """Follow the Remote's activities, when it is set up; the activity topic stays empty otherwise."""
    settings, hub_status, bus = app[SETTINGS], app[STATUS], app[BUS]
    if not settings.remote_enabled:
        bus.set_snapshot("activity", lambda: {"current": [], "activities": [], "remote": dict(hub_status.remote)})
        return []

    def on_change() -> None:
        hub_status.set_remote(**remote.status)
        bus.publish("activity", remote.state())
        if remote.activities:
            app[RUNNER].set_remote_activities([activity["name"] for activity in remote.activities.values()])

    remote = Remote(
        settings.remote_host,
        settings.remote_pin,
        settings.data_dir,
        session,
        on_change=on_change,
        on_activity=app[RUNNER].remote_activity_changed,
    )
    bus.set_snapshot("activity", remote.state)
    return [asyncio.create_task(remote.run())]


@web.middleware
async def _errors_as_json(request: web.Request, handler: Handler) -> web.StreamResponse:
    """Answer every API error as {"error": "..."} with a fitting status."""
    try:
        return await handler(request)
    except JellyfinError as err:
        _LOG.warning("%s", err)
        return web.json_response({"error": str(err)}, status=err.status)
    except web.HTTPException as err:
        if not request.path.startswith("/api/") or err.status < 400:
            raise
        return web.json_response({"error": err.reason}, status=err.status)


# =============================================================================
# Hub
# =============================================================================


async def health(_: web.Request) -> web.Response:
    """Answer that the hub is running, without asking Jellyfin (for Docker's health check)."""
    return web.json_response({"ok": True})


async def live_connection(request: web.Request) -> web.WebSocketResponse:
    """Serve the live connection the Remote follows changes on."""
    return await websocket(request, request.app[BUS], request.app[RUNNER])


async def status(request: web.Request) -> web.Response:
    """Report the hub's version and whether Jellyfin answers and accepts the sign-in."""
    client = request.app[CLIENT]
    live_state = request.app[STATUS].jellyfin
    jellyfin: dict[str, Any] = {
        "url": request.app[SETTINGS].jellyfin_url,
        "reachable": False,
        "signed_in": False,
        "live": live_state["live"],
        "live_error": None if live_state["live"] else live_state["error"],
    }
    try:
        jellyfin |= await client.server_info()
        jellyfin["reachable"] = True
        await client.user_id()
        jellyfin["signed_in"] = True
    except JellyfinError as err:
        jellyfin["error"] = str(err)
    return web.json_response(
        {
            "hub": {"version": __version__},
            "jellyfin": jellyfin,
            "home_assistant": request.app[STATUS].home_assistant,
            "remote": request.app[STATUS].remote,
        }
    )


async def index(_: web.Request) -> web.FileResponse:
    """Serve the test page."""
    return web.FileResponse(WEB_DIR / "index.html")


# =============================================================================
# Library
# =============================================================================


async def libraries(request: web.Request) -> web.Response:
    """List the user's libraries."""
    found = await request.app[CLIENT].libraries()
    return web.json_response({"libraries": [library.to_dict() for library in found]})


async def library_items(request: web.Request) -> web.Response:
    """Return one page of a library's poster wall: ?start=0&limit=50&sort=name|added|year|played|score."""
    library_id = _checked_id(request, "library_id")
    start, limit = _paging(request)
    sort = request.query.get("sort", "name")
    if sort not in SORTS:
        raise web.HTTPBadRequest(reason="sort must be one of: " + ", ".join(SORTS))
    items, total = await request.app[CLIENT].library_items(library_id, start, limit, sort)
    return web.json_response({"items": [i.to_dict() for i in items], "start": start, "total": total})


async def latest(request: web.Request) -> web.Response:
    """Return a library's Recently Added row: ?limit=20."""
    library_id = _checked_id(request, "library_id")
    _, limit = _paging(request, default_limit=20)
    items = await request.app[CLIENT].latest(library_id, limit)
    return web.json_response({"items": [i.to_dict() for i in items]})


async def continue_watching(request: web.Request) -> web.Response:
    """Return the Continue Watching row: ?limit=20."""
    _, limit = _paging(request, default_limit=20)
    items = await request.app[CLIENT].continue_watching(limit)
    return web.json_response({"items": [i.to_dict() for i in items]})


async def item(request: web.Request) -> web.Response:
    """Return everything the info screen shows about one item."""
    detail = await request.app[CLIENT].item(_checked_id(request, "item_id"))
    return web.json_response(detail.to_dict())


async def children(request: web.Request) -> web.Response:
    """Return what is inside an item, such as a show's seasons: ?start=0&limit=100."""
    item_id = _checked_id(request, "item_id")
    start, limit = _paging(request, default_limit=100)
    items, total = await request.app[CLIENT].children(item_id, start, limit)
    return web.json_response({"items": [i.to_dict() for i in items], "start": start, "total": total})


# =============================================================================
# Activities
# =============================================================================


async def activities(request: web.Request) -> web.Response:
    """List the activities, any mistakes in the activity file, and the latest runs."""
    return web.json_response(request.app[RUNNER].state())


async def run_activity(request: web.Request) -> web.Response:
    """Start or turn off an activity (a dry run, in this version)."""
    activity_id, action = request.match_info["activity_id"], request.match_info["action"]
    try:
        report = request.app[RUNNER].run(activity_id, action, "API")
    except KeyError as err:
        raise web.HTTPNotFound(reason=f"No activity named {activity_id!r}") from err
    return web.json_response(report)


def _ha_states(app: web.Application) -> dict[str, dict[str, Any]] | None:
    """Return Home Assistant's entity states, or None when it isn't set up or connected."""
    home_assistant = app.get(HOME_ASSISTANT)
    if home_assistant is None or not home_assistant.status["connected"]:
        return None
    return home_assistant.states


# =============================================================================
# Artwork
# =============================================================================


async def art(request: web.Request) -> web.Response:
    """Serve a picture at one of the Remote's sizes: /art/<item>/<preset>.jpg?tag=<tag>."""
    item_id, preset = request.match_info["item_id"], request.match_info["preset"]
    tag = request.query.get("tag", "")
    cache = request.app[ART]
    if not cache.valid(item_id, preset, tag):
        raise web.HTTPNotFound()
    try:
        image = await cache.get(item_id, preset, tag)
    except JellyfinError as err:
        _LOG.warning("Could not get %s for %s: %s", preset, item_id, err)
        raise web.HTTPServiceUnavailable() from err
    if image is None:
        raise web.HTTPNotFound()
    return web.Response(
        body=image,
        content_type="image/jpeg",
        headers={"Cache-Control": f"public, max-age={ART_CACHE_SECONDS}, immutable"},
    )


# =============================================================================
# Helpers
# =============================================================================


def _checked_id(request: web.Request, name: str) -> str:
    """Return an id from the path, refusing anything that isn't one of Jellyfin's ids."""
    value = request.match_info[name]
    if not _ID.match(value):
        raise web.HTTPBadRequest(reason=f"{name} is not a valid id")
    return value


def _paging(request: web.Request, default_limit: int = 50) -> tuple[int, int]:
    """Read ?start= and ?limit= from a request, keeping them within bounds."""
    try:
        start = int(request.query.get("start", 0))
        limit = int(request.query.get("limit", default_limit))
    except ValueError as err:
        raise web.HTTPBadRequest(reason="start and limit must be numbers") from err
    return max(0, start), min(max(1, limit), MAX_PAGE)
