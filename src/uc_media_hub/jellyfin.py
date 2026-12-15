"""
Talks to the Jellyfin server.

Signs in with an API key and reads one user's libraries, items, Continue
Watching and artwork. Uses Jellyfin's current API routes (10.9 and newer).

:license: MIT, see LICENSE for more details.
"""

import asyncio
import logging
from typing import Any

import aiohttp

from uc_media_hub import __version__
from uc_media_hub.config import Settings
from uc_media_hub.models import Item, ItemDetail, Library

_LOG = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=15, connect=5)

LIST_FIELDS = "PrimaryImageAspectRatio,ProductionYear,ChildCount"
"""Extra fields asked for in lists; Jellyfin leaves them out otherwise."""

DETAIL_FIELDS = "Overview,Genres,Taglines,MediaStreams,MediaSources,ProductionYear,ChildCount"
"""Extra fields asked for on the info screen."""

LIBRARY_ITEM_TYPES = {
    "movies": "Movie",
    "tvshows": "Series",
    "boxsets": "BoxSet",
    "music": "MusicAlbum",
    "homevideos": "Video",
}
"""What a library's poster wall lists, by library type: movies, not their files; shows, not episodes."""

SORTS = {
    "name": ("SortName", "Ascending"),
    "added": ("DateCreated,SortName", "Descending"),
    "year": ("ProductionYear,SortName", "Descending"),
    "played": ("DatePlayed,SortName", "Descending"),
    "score": ("CommunityRating,SortName", "Descending"),
}
"""The orders a poster wall can be sorted in."""

IMAGE_TYPES = ("Primary", "Backdrop", "Thumb", "Logo")


class JellyfinError(Exception):
    """Jellyfin could not be reached, refused the API key, or answered with an error."""

    def __init__(self, message: str, status: int = 502) -> None:
        """Keep the HTTP status the hub should answer with."""
        super().__init__(message)
        self.status = status


class JellyfinClient:
    """One user's view of a Jellyfin server."""

    def __init__(self, settings: Settings, session: aiohttp.ClientSession, device_id: str) -> None:
        """Set up the client; nothing is sent until the first request."""
        self._base = settings.jellyfin_url
        self._user_name = settings.jellyfin_user
        self._session = session
        self._device_id = device_id
        self._headers = {"Authorization": f'MediaBrowser Token="{settings.jellyfin_api_key}"'}
        self._user_id: str | None = None
        self._user_lock = asyncio.Lock()
        self._library_types: dict[str, str] = {}

    @property
    def session(self) -> aiohttp.ClientSession:
        """Return the connection pool, for the live-updates socket."""
        return self._session

    # =========================================================================
    # Server and user
    # =========================================================================

    async def server_info(self) -> dict[str, Any]:
        """Return the server's name and version (needs no sign-in)."""
        info = await self._get_json("/System/Info/Public", authorized=False)
        return {"name": info.get("ServerName"), "version": info.get("Version")}

    async def user_id(self) -> str:
        """
        Return the configured user's id, looking it up by name the first time.

        :raises JellyfinError: the server is unreachable, the key is refused, or no user has that name
        """
        async with self._user_lock:
            if self._user_id is None:
                users = await self._get_json("/Users")
                wanted = self._user_name.casefold()
                match = next((user for user in users if str(user.get("Name", "")).casefold() == wanted), None)
                if match is None:
                    names = ", ".join(str(user.get("Name")) for user in users)
                    raise JellyfinError(f"No Jellyfin user named {self._user_name!r} (users: {names})", 404)
                self._user_id = str(match["Id"])
                _LOG.info("Signed in to Jellyfin as %s", match.get("Name"))
            return self._user_id

    # =========================================================================
    # Libraries and items
    # =========================================================================

    async def libraries(self) -> list[Library]:
        """Return the user's libraries, in the order set in Jellyfin."""
        reply = await self._get_json("/UserViews", userId=await self.user_id())
        views = reply.get("Items") or []
        self._library_types = {str(view.get("Id")): str(view.get("CollectionType", "")) for view in views}
        return [Library.from_jellyfin(view) for view in views]

    async def library_items(
        self, library_id: str, start: int = 0, limit: int = 50, sort: str = "name"
    ) -> tuple[list[Item], int]:
        """Return one page of a library's poster wall, and how many items it has in total."""
        if library_id not in self._library_types:
            await self.libraries()
        library_type = self._library_types.get(library_id, "")
        item_type = LIBRARY_ITEM_TYPES.get(library_type)
        sort_by, sort_order = SORTS.get(sort, SORTS["name"])
        params: dict[str, Any] = {
            "userId": await self.user_id(),
            "parentId": library_id,
            "startIndex": start,
            "limit": limit,
            "sortBy": sort_by,
            "sortOrder": sort_order,
            "fields": LIST_FIELDS,
            "enableTotalRecordCount": "true",
            "imageTypeLimit": 1,
        }
        if item_type:
            params |= {"includeItemTypes": item_type, "recursive": "true"}
        if library_type == "movies":
            params["collapseBoxSetItems"] = "false"
        reply = await self._get_json("/Items", **params)
        return [Item.from_jellyfin(raw) for raw in reply.get("Items") or []], int(reply.get("TotalRecordCount") or 0)

    async def children(self, item_id: str, start: int = 0, limit: int = 100) -> tuple[list[Item], int]:
        """Return what is inside an item: a show's seasons, a season's episodes, a collection's movies."""
        reply = await self._get_json(
            "/Items",
            userId=await self.user_id(),
            parentId=item_id,
            startIndex=start,
            limit=limit,
            sortBy="ParentIndexNumber,IndexNumber,SortName",
            fields=LIST_FIELDS,
            enableTotalRecordCount="true",
            imageTypeLimit=1,
        )
        return [Item.from_jellyfin(raw) for raw in reply.get("Items") or []], int(reply.get("TotalRecordCount") or 0)

    async def continue_watching(self, limit: int = 20) -> list[Item]:
        """Return the user's Continue Watching row."""
        reply = await self._get_json(
            "/UserItems/Resume",
            userId=await self.user_id(),
            limit=limit,
            mediaTypes="Video",
            fields=LIST_FIELDS,
            imageTypeLimit=1,
        )
        return [Item.from_jellyfin(raw) for raw in reply.get("Items") or []]

    async def latest(self, library_id: str, limit: int = 20) -> list[Item]:
        """Return a library's Recently Added row, with new episodes grouped under their show."""
        reply = await self._get_json(
            "/Items/Latest",
            userId=await self.user_id(),
            parentId=library_id,
            limit=limit,
            groupItems="true",
            fields=LIST_FIELDS,
            imageTypeLimit=1,
        )
        return [Item.from_jellyfin(raw) for raw in reply or []]

    async def item(self, item_id: str) -> ItemDetail:
        """Return everything the info screen shows about one item."""
        raw = await self._get_json(f"/Items/{item_id}", userId=await self.user_id(), fields=DETAIL_FIELDS)
        return ItemDetail.from_jellyfin(raw)

    # =========================================================================
    # Artwork
    # =========================================================================

    async def image(self, item_id: str, image_type: str, width: int, height: int, tag: str | None) -> bytes | None:
        """
        Return an item's picture, cropped and scaled by Jellyfin to fill width × height, as JPEG.

        Returns None when the item has no picture of that type.
        """
        if image_type not in IMAGE_TYPES:
            raise ValueError(f"Unknown image type {image_type!r}")
        params: dict[str, Any] = {"fillWidth": width, "fillHeight": height, "quality": 85, "format": "Jpg"}
        if tag:
            params["tag"] = tag
        url = f"{self._base}/Items/{item_id}/Images/{image_type}"
        try:
            async with self._session.get(url, params=params, headers=self._headers, timeout=REQUEST_TIMEOUT) as resp:
                if resp.status == 404:
                    return None
                _raise_for_status(resp.status, url)
                return await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise _unreachable(self._base, err) from err

    # =========================================================================
    # Signing in as the user, for live updates
    # =========================================================================

    async def quick_connect_token(self) -> str:
        """
        Sign in as the configured user through Quick Connect and return their access token.

        The hub starts the request and, being an administrator through its API
        key, approves it for the user itself, so nobody has to type a code.
        The token is what Jellyfin's live updates need: it sends them only to
        a user's own sessions, never to an API key.

        :raises JellyfinError: Quick Connect is off, or a step failed
        """
        user_id = await self.user_id()
        started = await self._post_json("/QuickConnect/Initiate", headers=self.device_headers())
        secret, code = started.get("Secret"), started.get("Code")
        if not secret or not code:
            raise JellyfinError("Jellyfin did not start Quick Connect")
        approved = await self._post_json("/QuickConnect/Authorize", headers=self._headers, code=code, userId=user_id)
        if approved is not True:
            raise JellyfinError(f"Jellyfin did not approve Quick Connect for {self._user_name}")
        signed_in = await self._post_json(
            "/Users/AuthenticateWithQuickConnect", headers=self.device_headers(), body={"Secret": secret}
        )
        token = signed_in.get("AccessToken")
        if not token:
            raise JellyfinError("Jellyfin did not return an access token")
        _LOG.info("Signed in to Jellyfin's live updates as %s", self._user_name)
        return str(token)

    def device_headers(self, token: str | None = None) -> dict[str, str]:
        """Return the headers naming the hub as a Jellyfin device, with the user's token when given."""
        value = (
            f'MediaBrowser Client="uc-media-hub", Device="uc-media-hub", '
            f'DeviceId="{self._device_id}", Version="{__version__}"'
        )
        return {"Authorization": value + (f', Token="{token}"' if token else "")}

    def socket_url(self) -> str:
        """Return the address of Jellyfin's live updates socket."""
        return self._base.replace("http", "ws", 1) + "/socket"

    # =========================================================================
    # Requests
    # =========================================================================

    async def _post_json(
        self, path: str, headers: dict[str, str], body: dict[str, Any] | None = None, **params: Any
    ) -> Any:
        """POST to Jellyfin and return its JSON."""
        url = f"{self._base}{path}"
        try:
            async with self._session.post(
                url, params=params, json=body, headers=headers, timeout=REQUEST_TIMEOUT
            ) as resp:
                if resp.status == 401 and path.startswith("/QuickConnect"):
                    raise JellyfinError(
                        "Quick Connect is turned off in Jellyfin: turn it on under Dashboard → General", 409
                    )
                _raise_for_status(resp.status, url)
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise _unreachable(self._base, err) from err
        except ValueError as err:
            raise JellyfinError(f"Jellyfin sent something that is not JSON for {path}") from err

    async def _get_json(self, path: str, authorized: bool = True, **params: Any) -> Any:
        """GET a path from Jellyfin and return its JSON."""
        url = f"{self._base}{path}"
        headers = self._headers if authorized else {}
        try:
            async with self._session.get(url, params=params, headers=headers, timeout=REQUEST_TIMEOUT) as resp:
                _raise_for_status(resp.status, url)
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise _unreachable(self._base, err) from err
        except ValueError as err:
            raise JellyfinError(f"Jellyfin sent something that is not JSON for {path}") from err


def _raise_for_status(status: int, url: str) -> None:
    """Turn Jellyfin's error answers into JellyfinError."""
    if status < 400:
        return
    if status == 401:
        raise JellyfinError("Jellyfin refused the API key: check JELLYFIN_API_KEY", 502)
    if status == 404:
        raise JellyfinError(f"Not found in Jellyfin: {url}", 404)
    raise JellyfinError(f"Jellyfin answered {status} for {url}", 502)


def _unreachable(base: str, err: BaseException) -> JellyfinError:
    """Describe a failed connection to Jellyfin."""
    return JellyfinError(f"Could not reach Jellyfin at {base}: {err or type(err).__name__}", 503)
