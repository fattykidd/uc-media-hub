"""
Follows Home Assistant's device states over its WebSocket API.

Home Assistant runs on its own machine and never sleeps, so it is the hub's
source for device states (see the message format design). The hub reads every
state once on connecting, then each change as Home Assistant reports it.

:license: MIT, see LICENSE for more details.
"""

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import aiohttp

from uc_media_hub.reconnect import stay_connected

_LOG = logging.getLogger(__name__)

RETRY_SECONDS = (2, 5, 10, 30, 60)
"""Waits between reconnection attempts; the last repeats."""

CONNECT_TIMEOUT = 15


class HomeAssistantError(Exception):
    """Home Assistant refused the token or answered something unexpected."""


class HomeAssistant:  # pylint: disable=too-few-public-methods
    """One connection to Home Assistant, kept open, with every entity's latest state."""

    def __init__(
        self,
        url: str,
        token: str,
        session: aiohttp.ClientSession,
        on_state: Callable[[str, dict[str, Any] | None], None],
        on_status: Callable[[dict[str, Any]], None],
    ) -> None:
        """Set up; nothing connects until run()."""
        self._url = url.replace("http", "ws", 1) + "/api/websocket"
        self._token = token
        self._session = session
        self._on_state = on_state
        self._on_status = on_status
        self._next_id = 1
        self.states: dict[str, dict[str, Any]] = {}
        self.status: dict[str, Any] = {"connected": False, "error": None}

    async def run(self) -> None:
        """Stay connected to Home Assistant, reconnecting whenever the connection drops."""
        await stay_connected(self._follow, self._lost, RETRY_SECONDS, (HomeAssistantError,))

    def _lost(self, err: BaseException | None) -> None:
        """Report why the connection ended."""
        if err is None:
            error = "Home Assistant closed the connection"
        elif isinstance(err, HomeAssistantError):
            error = str(err)
        else:
            error = f"Could not reach Home Assistant: {err or type(err).__name__}"
        self._set_status(connected=False, error=error)

    async def _follow(self) -> None:
        """Connect, sign in, read every state, then follow changes until the connection ends."""
        async with asyncio.timeout(CONNECT_TIMEOUT):
            socket = await self._session.ws_connect(self._url, heartbeat=30)
        async with socket:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                await self._sign_in(socket)
                states = await self._request(socket, {"type": "get_states"})
                await self._request(socket, {"type": "subscribe_events", "event_type": "state_changed"})

            self.states = {state["entity_id"]: state for state in states if "entity_id" in state}
            for entity_id, state in self.states.items():
                self._on_state(entity_id, state)
            self._set_status(connected=True, error=None)
            _LOG.info("Following %d Home Assistant entities", len(self.states))

            async for message in socket:
                if message.type == aiohttp.WSMsgType.TEXT:
                    self._handle(message.json())
        self.states = {}

    async def _sign_in(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        """Answer Home Assistant's auth_required with the token."""
        greeting = await socket.receive_json()
        if greeting.get("type") != "auth_required":
            kind = greeting.get("type")
            raise HomeAssistantError(f"Home Assistant sent {kind!r} instead of asking to sign in")
        await socket.send_json({"type": "auth", "access_token": self._token})
        answer = await socket.receive_json()
        if answer.get("type") != "auth_ok":
            raise HomeAssistantError("Home Assistant refused the token: check HA_TOKEN")

    async def _request(self, socket: aiohttp.ClientWebSocketResponse, message: dict[str, Any]) -> Any:
        """Send one command and return its result."""
        request_id = self._next_id
        self._next_id += 1
        await socket.send_json({"id": request_id} | message)
        while True:
            answer = await socket.receive_json()
            if answer.get("id") == request_id and answer.get("type") == "result":
                if not answer.get("success"):
                    error = (answer.get("error") or {}).get("message", "unknown error")
                    command = message.get("type")
                    raise HomeAssistantError(f"Home Assistant refused {command}: {error}")
                return answer.get("result")

    def _handle(self, message: dict[str, Any]) -> None:
        """Act on a state change."""
        if message.get("type") != "event":
            return
        data = (message.get("event") or {}).get("data") or {}
        entity_id = data.get("entity_id")
        if not entity_id:
            return
        new_state = data.get("new_state")
        if new_state:
            self.states[entity_id] = new_state
        else:
            self.states.pop(entity_id, None)
        self._on_state(entity_id, new_state)

    def _set_status(self, **changes: Any) -> None:
        """Update the connection's status, reporting it when anything changed."""
        updated = self.status | changes
        if updated != self.status:
            self.status = updated
            if updated["error"]:
                _LOG.warning("%s", updated["error"])
            self._on_status(updated)
