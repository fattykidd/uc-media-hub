"""
What's playing, on every player, as one list: the now_playing topic.

Two sources feed it:

- Jellyfin's sessions, for anything playing from Jellyfin, JellyELEC
  included. These name the exact item, so they carry its poster, backdrop
  and details.
- Home Assistant's media players, for everything else: Batocera, the WiiM,
  the Apple TV and so on.

A player that both report (JellyELEC is a Jellyfin session and a Kodi player
in Home Assistant) would show twice; while both play the same title, the
Home Assistant copy is left out.

:license: MIT, see LICENSE for more details.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from uc_media_hub.events import EventBus
from uc_media_hub.models import Item

_LOG = logging.getLogger(__name__)

TICKS_PER_SECOND = 10_000_000
"""Jellyfin counts positions in 100-nanosecond ticks."""

SEEK_SECONDS = 10
"""A position this far from where it should be by now means a seek, worth telling the Remote."""

PLAYING_STATES = ("playing", "paused")


class NowPlaying:
    """Keeps what's playing and tells the bus when it changes."""

    def __init__(self, bus: EventBus, ha_url: str = "", ha_players: tuple[str, ...] = ()) -> None:
        """Start with nothing playing."""
        self._bus = bus
        self._ha_url = ha_url
        self._ha_players = set(ha_players)
        self._jellyfin: dict[str, dict[str, Any]] = {}
        self._ha: dict[str, dict[str, Any]] = {}
        self._sent: list[dict[str, Any]] = []
        bus.set_snapshot("now_playing", lambda: {"sources": self.sources()})

    def sources(self) -> list[dict[str, Any]]:
        """Return everything playing or paused, Jellyfin's first, each player once."""
        jellyfin = sorted(self._jellyfin.values(), key=lambda s: s["name"].casefold())
        titles = {source["title"].casefold() for source in jellyfin if source["title"]}
        ha = sorted(
            (source for source in self._ha.values() if source["title"].casefold() not in titles),
            key=lambda s: s["name"].casefold(),
        )
        return jellyfin + ha

    # =========================================================================
    # Jellyfin sessions
    # =========================================================================

    def update_jellyfin(self, sessions: list[dict[str, Any]], user_id: str) -> None:
        """Take Jellyfin's latest list of sessions, keeping the user's that are playing something."""
        found: dict[str, dict[str, Any]] = {}
        for session in sessions:
            if str(session.get("UserId", "")).replace("-", "") != user_id.replace("-", ""):
                continue
            source = _jellyfin_source(session)
            if source:
                found[source["source"]] = source
        self._jellyfin = found
        self._publish_if_changed()

    # =========================================================================
    # Home Assistant media players
    # =========================================================================

    def update_ha(self, entity_id: str, state: dict[str, Any] | None) -> None:
        """Take a Home Assistant media player's new state; None when it was removed."""
        if not entity_id.startswith("media_player.") or (self._ha_players and entity_id not in self._ha_players):
            return
        source = _ha_source(entity_id, state, self._ha_url) if state else None
        if source:
            self._ha[entity_id] = source
        else:
            self._ha.pop(entity_id, None)
        self._publish_if_changed()

    def clear_ha(self) -> None:
        """Forget Home Assistant's players, when the connection to it is lost."""
        if self._ha:
            self._ha = {}
            self._publish_if_changed()

    # =========================================================================
    # Sending
    # =========================================================================

    def _publish_if_changed(self) -> None:
        """
        Publish when something the Remote shows changed: a player, its state, its title, or a seek.

        Positions move on every Jellyfin report; the Remote moves its own progress
        bar between updates, so plain progress isn't worth a message.
        """
        current = self.sources()
        if _differs(self._sent, current):
            self._sent = current
            self._bus.publish("now_playing", {"sources": current})


def _jellyfin_source(session: dict[str, Any]) -> dict[str, Any] | None:
    """Build a source from a Jellyfin session, or None when it isn't playing anything."""
    raw = session.get("NowPlayingItem")
    if not raw:
        return None
    item = Item.from_jellyfin(raw)
    play_state = session.get("PlayState") or {}
    ticks = play_state.get("PositionTicks")
    runtime = raw.get("RunTimeTicks")
    device = session.get("DeviceId") or session.get("Id")
    return {
        "source": f"jellyfin:{device}",
        "name": str(session.get("DeviceName") or session.get("Client") or "Jellyfin"),
        "origin": "jellyfin",
        "state": "paused" if play_state.get("IsPaused") else "playing",
        "title": item.name,
        "subtitle": item.subtitle or (str(item.year) if item.year else None),
        "item_id": item.id,
        "kind": item.kind,
        "poster": item.poster,
        "art": item.backdrop or item.still or item.poster,
        "position": int(ticks // TICKS_PER_SECOND) if ticks else 0,
        "duration": int(runtime // TICKS_PER_SECOND) if runtime else None,
        "updated_at": _now(),
    }


def _ha_source(entity_id: str, state: dict[str, Any], ha_url: str) -> dict[str, Any] | None:
    """Build a source from a Home Assistant media player's state, or None unless playing or paused."""
    if state.get("state") not in PLAYING_STATES:
        return None
    attributes = state.get("attributes") or {}
    title = str(attributes.get("media_title") or attributes.get("app_name") or "")
    picture = attributes.get("entity_picture")
    if picture and picture.startswith("/"):
        picture = ha_url + picture  # the link carries its own access token, so the Remote can load it
    position = attributes.get("media_position")
    duration = attributes.get("media_duration")
    return {
        "source": entity_id,
        "name": str(attributes.get("friendly_name") or entity_id),
        "origin": "home_assistant",
        "state": state["state"],
        "title": title,
        "subtitle": _ha_subtitle(attributes),
        "item_id": None,
        "kind": attributes.get("media_content_type"),
        "poster": None,
        "art": picture or None,
        "position": int(position) if isinstance(position, (int, float)) else None,
        "duration": int(duration) if isinstance(duration, (int, float)) else None,
        "updated_at": attributes.get("media_position_updated_at") or state.get("last_updated") or _now(),
    }


def _ha_subtitle(attributes: dict[str, Any]) -> str | None:
    """Return the second line: show and episode, artist and album, the source (Batocera's system), or the app."""
    series = attributes.get("media_series_name")
    if series:
        season, episode = attributes.get("media_season"), attributes.get("media_episode")
        number = " ".join(part for part in (f"S{season}" if season else "", f"E{episode}" if episode else "") if part)
        return " · ".join(part for part in (str(series), number) if part)
    artist, album = attributes.get("media_artist"), attributes.get("media_album_name")
    if artist or album:
        return " · ".join(str(part) for part in (artist, album) if part)
    title = attributes.get("media_title")
    for field in ("source", "app_name"):
        value = attributes.get(field)
        if value and value != title:
            return str(value)
    return None


def _differs(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> bool:
    """Tell whether the Remote would show something different, ignoring ordinary progress."""
    if [_identity(source) for source in before] != [_identity(source) for source in after]:
        return True
    for old, new in zip(before, after):
        if old["position"] is None or new["position"] is None:
            continue
        expected = old["position"]
        if old["state"] == "playing":
            expected += _seconds_between(old["updated_at"], new["updated_at"])
        if abs(new["position"] - expected) > SEEK_SECONDS:
            return True
    return False


def _identity(source: dict[str, Any]) -> tuple[Any, ...]:
    """The parts of a source that, when changed, the Remote must hear about at once."""
    return (source["source"], source["state"], source["title"], source["subtitle"], source["item_id"], source["art"])


def _seconds_between(earlier: str, later: str) -> float:
    """Return the seconds between two ISO times, or 0 when either can't be read."""
    try:
        return (datetime.fromisoformat(later) - datetime.fromisoformat(earlier)).total_seconds()
    except (TypeError, ValueError):
        return 0.0


def _now() -> str:
    """Return the time now, in UTC, to the second."""
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
