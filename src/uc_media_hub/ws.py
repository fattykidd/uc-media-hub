"""
The live connection: /api/v1/ws.

Every message is one JSON object with a kind: the UI sends `req`, the hub
answers each with a `resp` carrying the same id, and pushes changes as
`event`. The hub greets each connection with a `hello` event.

:license: MIT, see LICENSE for more details.
"""

import asyncio
import json
import logging
from typing import Any

from aiohttp import WSMsgType, web

from uc_media_hub import __version__
from uc_media_hub.events import TOPICS, EventBus
from uc_media_hub.runner import ActivityRunner

_LOG = logging.getLogger(__name__)

API_VERSION = 1
MESSAGES = ("subscribe", "unsubscribe", "run_activity")
"""The requests this version of the hub answers."""

HEARTBEAT_SECONDS = 20
"""How often the hub pings each connection; one that doesn't answer is closed."""

MAX_QUEUED = 500
"""Messages waiting for a slow connection before it is closed rather than fall further behind."""


class RequestError(Exception):
    """A request the hub refuses, with the error code the UI is sent."""

    def __init__(self, code: str, message: str) -> None:
        """Keep the code for the answer."""
        super().__init__(message)
        self.code = code


class Connection:
    """
    One Remote (or test page) following the hub.

    Everything it is sent, answers and events alike, goes through one queue,
    so messages leave in the order they were made and never interleave.
    """

    def __init__(self, socket: web.WebSocketResponse, bus: EventBus, runner: ActivityRunner, peer: str) -> None:
        """Set up the connection's outgoing queue; seq starts at 1."""
        self._socket = socket
        self._bus = bus
        self._runner = runner
        self._peer = peer
        self._seq = 0
        self._outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._overflowed = False
        self.topics: set[str] = set()

    def send_event(self, topic: str, data: dict[str, Any]) -> None:
        """Queue an event, numbered in order."""
        self._seq += 1
        self._queue({"kind": "event", "topic": topic, "seq": self._seq, "data": data})

    async def run(self) -> None:
        """Greet the connection, then answer its requests until it closes."""
        sender = asyncio.create_task(self._send_queued())
        try:
            self.send_event(
                "hello",
                {"hub_version": __version__, "api": API_VERSION, "topics": list(TOPICS), "msgs": list(MESSAGES)},
            )
            async for message in self._socket:
                if message.type == WSMsgType.TEXT:
                    self._answer(message.data)
                elif message.type == WSMsgType.ERROR:
                    _LOG.debug("%s closed with an error: %s", self._peer, self._socket.exception())
        finally:
            self._bus.remove(self)
            sender.cancel()

    def _answer(self, text: str) -> None:
        """Answer one request; a broken one still gets a resp, with its id when it had one."""
        request_id: Any = None
        try:
            request = _parse(text)
            request_id = request["id"]
            msg, data = str(request.get("msg", "")), request.get("data", {})
            if not isinstance(data, dict):
                raise RequestError("bad_request", '"data" must be an object')
            if msg not in MESSAGES:
                raise RequestError("unknown_msg", f"No request named {msg!r}")
            if msg == "run_activity":
                result = self._run_activity(data)
                self._queue({"kind": "resp", "id": request_id, "ok": True, "data": result})
                return
            topics = _topics(data)
        except RequestError as err:
            error = {"code": err.code, "message": str(err)}
            self._queue({"kind": "resp", "id": request_id, "ok": False, "error": error})
            return

        if msg == "subscribe":
            added = [topic for topic in topics if topic not in self.topics]
            self.topics.update(added)
            self._queue({"kind": "resp", "id": request_id, "ok": True, "data": {"topics": sorted(self.topics)}})
            for topic in added:  # each new topic's snapshot follows the answer
                self._bus.subscribe(self, topic)
        else:
            for topic in topics:
                self.topics.discard(topic)
                self._bus.unsubscribe(self, topic)
            self._queue({"kind": "resp", "id": request_id, "ok": True, "data": {"topics": sorted(self.topics)}})

    def _run_activity(self, data: dict[str, Any]) -> dict[str, Any]:
        """Start or turn off an activity: {"id": "coreelec", "action": "start" or "off"}."""
        activity_id, action = data.get("id"), data.get("action", "start")
        if not isinstance(activity_id, str) or action not in ("start", "off"):
            raise RequestError("bad_request", '"id" must name an activity, and "action" be start or off')
        try:
            return {"run": self._runner.run(activity_id, action, "UI")}
        except KeyError as err:
            raise RequestError("not_found", f"No activity named {activity_id!r}") from err

    def _queue(self, message: dict[str, Any]) -> None:
        """Queue a message; a connection too far behind is closed instead."""
        if self._overflowed:
            return
        if self._outbox.qsize() >= MAX_QUEUED:
            _LOG.warning("%s fell %d messages behind; closing it", self._peer, MAX_QUEUED)
            self._overflowed = True
            asyncio.ensure_future(self._socket.close())
            return
        self._outbox.put_nowait(message)

    async def _send_queued(self) -> None:
        """Send queued messages in order."""
        while True:
            message = await self._outbox.get()
            if self._socket.closed:
                return
            await self._socket.send_json(message)


def _parse(text: str) -> dict[str, Any]:
    """Check a request's envelope: an object, kind req, and a whole-number id."""
    try:
        request = json.loads(text)
    except ValueError as err:
        raise RequestError("bad_request", "Not JSON") from err
    if not isinstance(request, dict) or request.get("kind") != "req":
        raise RequestError("bad_request", 'Expected an object with "kind": "req"')
    request_id = request.get("id")
    if not isinstance(request_id, int) or isinstance(request_id, bool):
        raise RequestError("bad_request", '"id" must be a whole number')
    return request


def _topics(data: dict[str, Any]) -> list[str]:
    """Read and check the topics a subscribe or unsubscribe names."""
    topics = data.get("topics")
    if not isinstance(topics, list) or not all(isinstance(topic, str) for topic in topics):
        raise RequestError("bad_request", '"topics" must be a list of topic names')
    unknown = [topic for topic in topics if topic not in TOPICS]
    if unknown:
        raise RequestError("unknown_topic", "No topic named " + ", ".join(map(repr, unknown)))
    return topics


async def websocket(request: web.Request, bus: EventBus, runner: ActivityRunner) -> web.WebSocketResponse:
    """Serve one live connection."""
    socket = web.WebSocketResponse(heartbeat=HEARTBEAT_SECONDS)
    await socket.prepare(request)
    peer = request.remote or "unknown"
    _LOG.info("Live connection from %s", peer)
    await Connection(socket, bus, runner, peer).run()
    _LOG.info("Live connection from %s closed", peer)
    return socket
