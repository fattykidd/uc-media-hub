"""
Follows the Remote's activities over its Core API.

The hub creates its own API key the first time, with the web configurator PIN
(REMOTE_PIN), and keeps it in the data folder. It then reads the activities
once and follows their changes. The Remote closes the connection whenever it
sleeps; the hub keeps the last known activities, marked as such, and
reconnects when it wakes.

:license: MIT, see LICENSE for more details.
"""

import base64
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiohttp

from uc_media_hub.reconnect import stay_connected

_LOG = logging.getLogger(__name__)

KEY_NAME = "uc-media-hub"
KEY_FILE = "remote-session.json"
RETRY_SECONDS = (2, 5, 10, 30)
"""Waits between reconnection attempts; the last repeats. Short, as a sleeping Remote wakes often."""

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10, connect=5)
ACTIVE_STATES = ("ON", "RUNNING")
"""Activity states that count as running: on, or still working through its start sequence."""


class RemoteError(Exception):
    """The Remote refused the PIN or the API key, or answered something unexpected."""


class Remote:
    """One connection to the Remote's Core API, with the latest state of every activity."""

    def __init__(
        self,
        host: str,
        pin: str,
        data_dir: Path,
        session: aiohttp.ClientSession,
        *,
        on_change: Callable[[], None],
        on_activity: Callable[[str, str], None] | None = None,
    ) -> None:
        """
        Set up; nothing connects until run().

        on_change hears about anything the activity topic shows; on_activity hears
        each activity that turns on or off while the hub watches, by name and new
        state, so it can be acted on. Activities found already on when the hub
        (re)connects are not reported there: they started while it wasn't watching.
        """
        self._base = f"http://{host}"
        self._pin = pin
        self._key_file = data_dir / KEY_FILE
        self._session = session
        self._on_change = on_change
        self._on_activity = on_activity
        self._api_key = self._load_key()
        self.activities: dict[str, dict[str, Any]] = {}
        self._reported: dict[str, str] = {}
        """Each activity's last ON or OFF: a run reports ON, RUNNING per step, then ON again."""
        self.status: dict[str, Any] = {"configured": True, "connected": False, "error": None}

    def state(self) -> dict[str, Any]:
        """Return the activity topic's state: every activity, which are running, and whether that is current."""
        activities = sorted(self.activities.values(), key=lambda a: a["name"].casefold())
        return {
            "current": [a for a in activities if a["state"] in ACTIVE_STATES],
            "activities": activities,
            "remote": dict(self.status),
        }

    async def run(self) -> None:
        """Stay connected to the Remote, reconnecting whenever it sleeps or the connection drops."""
        await stay_connected(self._follow, self._lost, RETRY_SECONDS, (RemoteError,))

    def _lost(self, err: BaseException | None) -> None:
        """Report why the connection ended; the Remote closes it whenever it sleeps."""
        if err is None:
            error = "The Remote closed the connection (asleep?)"
        elif isinstance(err, RemoteError):
            error = str(err)
        else:
            error = f"Could not reach the Remote (asleep?): {err or type(err).__name__}"
        self._set_status(connected=False, error=error)

    async def _follow(self) -> None:
        """Connect, read every activity, then follow their changes until the connection ends."""
        if not self._api_key:
            self._api_key = await self._create_key()
        try:
            socket = await self._session.ws_connect(
                self._base.replace("http", "ws", 1) + "/ws", headers={"API-KEY": self._api_key}, heartbeat=30
            )
        except aiohttp.WSServerHandshakeError as err:
            if err.status in (401, 403):
                self._forget_key()
                raise RemoteError("The Remote refused the hub's API key; making a new one") from err
            raise
        async with socket:
            # New connections get every event by default; asking for activities makes sure of it.
            await socket.send_json(
                {"kind": "req", "id": 1, "msg": "subscribe_events", "msg_data": {"channels": ["entity_activity"]}}
            )
            await self._load_activities()
            # Whatever is on now started while the hub wasn't watching: note it, don't report it.
            self._reported = {
                key: "OFF" if activity["state"] == "OFF" else "ON"
                for key, activity in self.activities.items()
                if activity["state"] in ("ON", "OFF", "RUNNING")
            }
            self._set_status(connected=True, error=None)
            _LOG.info("Following %d activities on the Remote", len(self.activities))
            async for message in socket:
                if message.type == aiohttp.WSMsgType.TEXT:
                    await self._handle(json.loads(message.data))

    async def _handle(self, message: dict[str, Any]) -> None:
        """Act on an entity change; an activity's new state, or a request to reload everything."""
        if message.get("kind") != "event" or message.get("msg") != "entity_change":
            return
        change = message.get("msg_data") or {}
        if "entity_id" not in change:
            await self._load_activities()  # the Remote asks clients to reload all entities
            self._on_change()
            return
        if change.get("entity_type") != "activity":
            return
        entity_id = change["entity_id"]
        if change.get("event_type") == "DELETE":
            self.activities.pop(entity_id, None)
        else:
            new_state = change.get("new_state") or {}
            state = (new_state.get("attributes") or {}).get("state")
            known = self.activities.get(entity_id)
            if known is None or "name" in new_state:
                # New, renamed or corrected: read them all, then report any state that changed.
                before = {key: activity["state"] for key, activity in self.activities.items()}
                await self._load_activities()
                if state and entity_id in self.activities:
                    # The event's own state: a reload can already be a later one.
                    self.activities[entity_id]["state"] = state
                for key, activity in self.activities.items():
                    if key in before and activity["state"] != before[key]:
                        self._activity_changed(key, activity["name"], activity["state"])
            elif state and state != known["state"]:
                known["state"] = state
                self._activity_changed(entity_id, known["name"], state)
            else:
                return
        self._on_change()

    def _activity_changed(self, entity_id: str, name: str, state: str) -> None:
        """Report an activity turning on or off, once; steps in between (RUNNING) are only logged."""
        if state not in ("ON", "OFF") or self._reported.get(entity_id) == state:
            _LOG.debug("Remote activity %r is %s", name, state)
            return
        self._reported[entity_id] = state
        _LOG.info("Remote activity %r is %s", name, state)
        if self._on_activity:
            self._on_activity(name, state)

    async def _load_activities(self) -> None:
        """Read every activity and its state."""
        url = f"{self._base}/api/activities"
        headers = {"Authorization": f"Bearer {self._api_key}"}
        async with self._session.get(url, params={"limit": 100}, headers=headers, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status in (401, 403):
                self._forget_key()
                raise RemoteError("The Remote refused the hub's API key; making a new one")
            resp.raise_for_status()
            activities = await resp.json(content_type=None)
        self.activities = {
            str(a["entity_id"]): {
                "id": str(a["entity_id"]),
                "name": _text(a.get("name")) or str(a["entity_id"]),
                "state": str((a.get("attributes") or {}).get("state") or "UNKNOWN"),
            }
            for a in activities
            if "entity_id" in a
        }

    # =========================================================================
    # The hub's API key
    # =========================================================================

    async def _create_key(self) -> str:
        """Create the hub's API key with the web configurator PIN, replacing an old one of the same name."""
        if not self._pin:
            raise RemoteError("Set REMOTE_PIN (the web configurator PIN) so the hub can make its API key")
        login = base64.b64encode(f"web-configurator:{self._pin}".encode()).decode()
        auth = {"Authorization": f"Basic {login}"}
        url = f"{self._base}/api/auth/api_keys"
        async with self._session.get(url, headers=auth, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status == 401:
                raise RemoteError("The Remote refused the PIN: check REMOTE_PIN (Settings → Profile on the Remote)")
            resp.raise_for_status()
            for old in await resp.json(content_type=None):
                if old.get("name") == KEY_NAME:
                    old_url = url + "/" + str(old.get("key_id"))
                    async with self._session.delete(old_url, headers=auth, timeout=REQUEST_TIMEOUT):
                        pass
        body = {
            "name": KEY_NAME,
            "scopes": ["admin"],
            "active": True,
            "description": "uc-media-hub: follows activities",
        }
        async with self._session.post(url, json=body, headers=auth, timeout=REQUEST_TIMEOUT) as resp:
            if resp.status >= 400:
                raise RemoteError(f"The Remote would not make an API key ({resp.status}): {await resp.text()}")
            created = await resp.json(content_type=None)
        key = str(created.get("api_key") or "")
        if not key:
            raise RemoteError("The Remote made an API key but did not return it")
        if not created.get("active", True):
            _LOG.warning("Approve the uc-media-hub API key on the Remote's screen to let the hub follow activities")
        self._save_key(key)
        _LOG.info("Made an API key on the Remote for uc-media-hub")
        return key

    def _load_key(self) -> str:
        try:
            return str(json.loads(self._key_file.read_text(encoding="utf-8")).get("api_key") or "")
        except (OSError, ValueError):
            return ""

    def _save_key(self, key: str) -> None:
        try:
            self._key_file.parent.mkdir(parents=True, exist_ok=True)
            self._key_file.write_text(json.dumps({"api_key": key}), encoding="utf-8")
        except OSError as err:
            _LOG.warning("Could not save the Remote's API key to %s: %s", self._key_file, err)

    def _forget_key(self) -> None:
        self._api_key = ""
        self._save_key("")

    def _set_status(self, **changes: Any) -> None:
        """Update the connection's status, reporting it when anything changed."""
        updated = self.status | changes
        if updated != self.status:
            self.status = updated
            if updated["error"]:
                _LOG.info("%s", updated["error"])
            self._on_change()


def _text(value: Any) -> str:
    """Return a Core API name: plain text, or the English (else first) of a {language: text} map."""
    if isinstance(value, dict):
        return str(value.get("en") or value.get("en_US") or next(iter(value.values()), ""))
    return str(value or "")
