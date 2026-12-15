"""
Jellyfin's live updates, passed on as the hub's library and hub topics.

The hub keeps one connection to Jellyfin's socket, signed in as the
configured user (see JellyfinClient.quick_connect_token). When something is
watched, resumed, added or removed, Jellyfin says so there; the hub gathers
the changes for a moment and passes them on in one library event.

:license: MIT, see LICENSE for more details.
"""

import asyncio
import json
import logging
import uuid
from pathlib import Path
from typing import Any

import aiohttp

from uc_media_hub import __version__
from uc_media_hub.events import EventBus
from uc_media_hub.jellyfin import JellyfinClient, JellyfinError

_LOG = logging.getLogger(__name__)

BATCH_SECONDS = 1.0
"""How long changes are gathered before one library event goes out; finishing a movie sends several."""

KEEP_ALIVE_SECONDS = 30
"""How often the hub tells Jellyfin it is still there, until Jellyfin asks for another interval."""

RETRY_SECONDS = (2, 5, 10, 30, 60)
"""Waits between reconnection attempts; the last repeats."""

SESSION_FILE = "jellyfin-session.json"


class SessionStore:  # pylint: disable=too-few-public-methods
    """The hub's Jellyfin device id and the user's live-updates token, kept in the data folder."""

    def __init__(self, data_dir: Path) -> None:
        """Read what was saved, making a device id the first time."""
        self._path = data_dir / SESSION_FILE
        saved: dict[str, Any] = {}
        try:
            saved = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        self.device_id = str(saved.get("device_id") or uuid.uuid4().hex)
        self.token: str | None = saved.get("token") or None
        self._save()

    def set_token(self, token: str | None) -> None:
        """Remember a new token, or forget a refused one."""
        self.token = token
        self._save()

    def _save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps({"device_id": self.device_id, "token": self.token}), encoding="utf-8")
        except OSError as err:
            _LOG.warning("Could not save the Jellyfin session to %s: %s", self._path, err)


class JellyfinLive:
    """Follows Jellyfin's live updates and reports them on the bus."""

    def __init__(self, client: JellyfinClient, bus: EventBus, store: SessionStore) -> None:
        """Set up; nothing connects until run()."""
        self._client = client
        self._bus = bus
        self._store = store
        self._status: dict[str, Any] = {"reachable": False, "signed_in": False, "live": False, "error": None}
        self._pending: dict[str, set[str]] = {}
        self._flush: asyncio.TimerHandle | None = None
        bus.set_snapshot("hub", self.hub_state)
        bus.set_snapshot("library", dict)

    def hub_state(self) -> dict[str, Any]:
        """Return the hub topic's state: the hub's version and how Jellyfin is doing."""
        return {"version": __version__, "jellyfin": dict(self._status)}

    async def run(self) -> None:
        """Stay connected to Jellyfin's live updates, reconnecting whenever the connection drops."""
        failures = 0
        while True:
            try:
                await self._follow()
                failures = 0
            except JellyfinError as err:
                # 503 means Jellyfin didn't answer; anything else came from Jellyfin itself.
                self._set_status(reachable=err.status != 503, signed_in=False, live=False, error=str(err))
            except (aiohttp.ClientError, TimeoutError, OSError) as err:
                self._set_status(reachable=False, live=False, error=f"Live updates lost: {err or type(err).__name__}")
            wait = RETRY_SECONDS[min(failures, len(RETRY_SECONDS) - 1)]
            failures += 1
            _LOG.info("Reconnecting to Jellyfin's live updates in %d s", wait)
            await asyncio.sleep(wait)

    async def _follow(self) -> None:
        """Connect once and read Jellyfin's messages until the connection ends."""
        if not self._store.token:
            self._store.set_token(await self._client.quick_connect_token())
        session = self._client.session
        try:
            socket = await session.ws_connect(
                self._client.socket_url(), headers=self._client.device_headers(self._store.token), heartbeat=30
            )
        except aiohttp.WSServerHandshakeError as err:
            if err.status in (401, 403):
                _LOG.info("Jellyfin refused the saved live-updates token; signing in again")
                self._store.set_token(None)
                raise JellyfinError("Signing in to Jellyfin's live updates again", 502) from err
            raise

        async with socket:
            self._set_status(reachable=True, signed_in=True, live=True, error=None)
            _LOG.info("Following Jellyfin's live updates")
            keep_alive = asyncio.create_task(self._keep_alive(socket, KEEP_ALIVE_SECONDS))
            try:
                async for message in socket:
                    if message.type == aiohttp.WSMsgType.TEXT:
                        keep_alive = self._handle(socket, message.data, keep_alive)
            finally:
                keep_alive.cancel()
        self._set_status(live=False, error="Jellyfin closed the live-updates connection")

    def _handle(self, socket: aiohttp.ClientWebSocketResponse, text: str, keep_alive: asyncio.Task[None]) -> Any:
        """Act on one of Jellyfin's messages; returns the keep-alive task, replaced if Jellyfin set its pace."""
        try:
            message = json.loads(text)
        except ValueError:
            return keep_alive
        kind, data = message.get("MessageType"), message.get("Data")
        if kind == "ForceKeepAlive" and isinstance(data, (int, float)) and data > 0:
            keep_alive.cancel()
            return asyncio.create_task(self._keep_alive(socket, max(5, data / 2)))
        if kind == "UserDataChanged" and isinstance(data, dict):
            for entry in data.get("UserDataList") or []:
                self._note(_user_data_reason(entry), entry.get("ItemId"))
        elif kind == "LibraryChanged" and isinstance(data, dict):
            for field, reason in (("ItemsAdded", "added"), ("ItemsUpdated", "updated"), ("ItemsRemoved", "removed")):
                for item_id in data.get(field) or []:
                    self._note(reason, item_id)
        return keep_alive

    def _note(self, reason: str, item_id: Any) -> None:
        """Gather one change; the batch goes out shortly."""
        if not item_id:
            return
        self._pending.setdefault(reason, set()).add(str(item_id).replace("-", "").lower())
        if self._flush is None:
            self._flush = asyncio.get_running_loop().call_later(BATCH_SECONDS, self._send_batch)

    def _send_batch(self) -> None:
        """Send the gathered changes as one library event."""
        self._flush = None
        changes = [{"reason": reason, "items": sorted(items)} for reason, items in sorted(self._pending.items())]
        self._pending = {}
        if changes:
            self._bus.publish("library", {"changes": changes})

    def _set_status(self, **changes: Any) -> None:
        """Update how Jellyfin is doing, telling the hub topic when anything changed."""
        updated = self._status | changes
        if updated != self._status:
            self._status = updated
            if updated["error"]:
                _LOG.warning("%s", updated["error"])
            self._bus.publish("hub", self.hub_state())

    @staticmethod
    async def _keep_alive(socket: aiohttp.ClientWebSocketResponse, every: float) -> None:
        """Tell Jellyfin the hub is still there, so it keeps the connection open."""
        while not socket.closed:
            await socket.send_json({"MessageType": "KeepAlive"})
            await asyncio.sleep(every)


def _user_data_reason(entry: dict[str, Any]) -> str:
    """Name a change to the user's data for an item: played, progress, or updated (unplayed, favourite...)."""
    if entry.get("Played"):
        return "played"
    if entry.get("PlaybackPositionTicks"):
        return "progress"
    return "updated"
