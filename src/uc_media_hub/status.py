"""
How the hub's connections are doing: the hub topic.

:license: MIT, see LICENSE for more details.
"""

import logging
from typing import Any

from uc_media_hub import __version__
from uc_media_hub.events import EventBus

_LOG = logging.getLogger(__name__)


class HubStatus:
    """The state of Jellyfin and Home Assistant, sent on the hub topic whenever it changes."""

    def __init__(self, bus: EventBus, ha_configured: bool, remote_configured: bool) -> None:
        """Start with nothing connected."""
        self._bus = bus
        self.jellyfin: dict[str, Any] = {"reachable": False, "signed_in": False, "live": False, "error": None}
        self.home_assistant: dict[str, Any] = {"configured": ha_configured, "connected": False, "error": None}
        self.remote: dict[str, Any] = {"configured": remote_configured, "connected": False, "error": None}
        bus.set_snapshot("hub", self.state)

    def state(self) -> dict[str, Any]:
        """Return the hub topic's state."""
        return {
            "version": __version__,
            "jellyfin": dict(self.jellyfin),
            "home_assistant": dict(self.home_assistant),
            "remote": dict(self.remote),
        }

    def set_jellyfin(self, **changes: Any) -> None:
        """Update Jellyfin's part, publishing when anything changed."""
        self._update(self.jellyfin, changes)

    def set_home_assistant(self, **changes: Any) -> None:
        """Update Home Assistant's part, publishing when anything changed."""
        self._update(self.home_assistant, changes)

    def set_remote(self, **changes: Any) -> None:
        """Update the Remote's part, publishing when anything changed."""
        self._update(self.remote, changes)

    def _update(self, part: dict[str, Any], changes: dict[str, Any]) -> None:
        if all(part.get(key) == value for key, value in changes.items()):
            return
        part.update(changes)
        if changes.get("error"):
            _LOG.warning("%s", changes["error"])
        self._bus.publish("hub", self.state())
