"""
Topics the hub pushes to the Remote, and who is following each.

Each topic keeps its current state, which a new subscriber gets straight
away as a snapshot; after that, subscribers get every change as it happens.

:license: MIT, see LICENSE for more details.
"""

import logging
from collections.abc import Callable
from typing import Any, Protocol

_LOG = logging.getLogger(__name__)

TOPICS = ("hub", "library", "now_playing", "activity", "automation")
"""The topics this version of the hub offers."""


class Subscriber(Protocol):  # pylint: disable=too-few-public-methods
    """Anything that can be sent events: one WebSocket connection."""

    def send_event(self, topic: str, data: dict[str, Any]) -> None:
        """Queue an event for sending; never blocks."""


class EventBus:
    """Hands each change to the connections following its topic."""

    def __init__(self) -> None:
        """Start with no subscribers and an empty state for every topic."""
        self._subscribers: dict[str, set[Subscriber]] = {topic: set() for topic in TOPICS}
        self._snapshots: dict[str, Callable[[], dict[str, Any]]] = {}

    def set_snapshot(self, topic: str, snapshot: Callable[[], dict[str, Any]]) -> None:
        """Say how to build a topic's current state, sent to each new subscriber."""
        self._snapshots[topic] = snapshot

    def subscribe(self, subscriber: Subscriber, topic: str) -> None:
        """Follow a topic, and send its current state at once."""
        self._subscribers[topic].add(subscriber)
        snapshot = self._snapshots.get(topic)
        subscriber.send_event(topic, {"snapshot": True} | (snapshot() if snapshot else {}))

    def unsubscribe(self, subscriber: Subscriber, topic: str) -> None:
        """Stop following a topic."""
        self._subscribers[topic].discard(subscriber)

    def remove(self, subscriber: Subscriber) -> None:
        """Forget a connection that closed."""
        for followers in self._subscribers.values():
            followers.discard(subscriber)

    def publish(self, topic: str, data: dict[str, Any]) -> None:
        """Send a change to everyone following its topic."""
        followers = self._subscribers[topic]
        _LOG.debug("%s → %d subscriber(s): %s", topic, len(followers), data)
        for subscriber in list(followers):
            subscriber.send_event(topic, data)

    def subscriber_count(self) -> int:
        """Return how many connections follow at least one topic."""
        return len(set().union(*self._subscribers.values()))
