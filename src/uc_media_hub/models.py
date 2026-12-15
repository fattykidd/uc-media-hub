"""
What the hub serves: libraries and items in one small, stable shape.

Jellyfin's own replies are large and change between versions. The Remote only
ever sees these, so the UI does not need to know Jellyfin at all.

:license: MIT, see LICENSE for more details.
"""

from dataclasses import asdict, dataclass, field
from typing import Any

TICKS_PER_MINUTE = 600_000_000
"""Jellyfin counts running time in 100-nanosecond ticks."""

LIBRARY_KINDS = {
    "movies": "movies",
    "tvshows": "shows",
    "music": "music",
    "livetv": "live_tv",
    "boxsets": "collections",
    "homevideos": "videos",
}
"""Jellyfin's library types, and the names the hub uses for them."""

ITEM_KINDS = {
    "Movie": "movie",
    "Series": "series",
    "Season": "season",
    "Episode": "episode",
    "BoxSet": "collection",
    "MusicAlbum": "album",
    "Audio": "track",
    "Video": "video",
    "TvChannel": "channel",
    "Folder": "folder",
    "CollectionFolder": "folder",
}
"""Jellyfin's item types, and the names the hub uses for them."""


def art_url(item_id: str, preset: str, tag: str | None) -> str | None:
    """Return the hub's link to a picture, or None when the item has none."""
    if not item_id or not tag:
        return None
    return f"/art/{item_id}/{preset}.jpg?tag={tag}"


@dataclass(frozen=True)
class Library:
    """One of the user's libraries, such as Movies or Shows."""

    id: str
    name: str
    kind: str
    """movies, shows, music, live_tv, collections, videos or other."""

    art: str | None
    """Link to the library's wide picture."""

    def to_dict(self) -> dict[str, Any]:
        """Return the library as JSON-ready data."""
        return asdict(self)

    @classmethod
    def from_jellyfin(cls, view: dict[str, Any]) -> "Library":
        """Build from one entry of Jellyfin's user views."""
        view_id = str(view.get("Id", ""))
        return cls(
            id=view_id,
            name=str(view.get("Name", "")),
            kind=LIBRARY_KINDS.get(str(view.get("CollectionType", "")), "other"),
            art=art_url(view_id, "still", (view.get("ImageTags") or {}).get("Primary")),
        )


@dataclass(frozen=True)
class Item:
    """A movie, show, episode or other entry, as shown on a poster wall or in a row."""

    id: str
    name: str
    kind: str
    """movie, series, season, episode, collection, album, track, video, channel, folder or other."""

    year: int | None
    runtime: int | None
    """Running time in minutes."""

    rating: str | None
    """Age rating, such as PG-13."""

    score: float | None
    """Community score out of 10."""

    played: bool
    progress: int | None
    """Percent watched, when part-way through."""

    unplayed: int | None
    """Episodes left to watch, for shows and seasons."""

    subtitle: str | None
    """For episodes: the show, season and episode, such as "Severance · S2 E4"."""

    series_id: str | None
    poster: str | None
    """Link to the tall poster (for episodes, their show's)."""

    backdrop: str | None
    """Link to the wide background picture."""

    still: str | None
    """Link to a wide picture of the item itself, such as an episode's still."""

    def to_dict(self) -> dict[str, Any]:
        """Return the item as JSON-ready data."""
        return asdict(self)

    @classmethod
    def from_jellyfin(cls, raw: dict[str, Any]) -> "Item":
        """Build from one of Jellyfin's items."""
        return cls(**_item_fields(raw))


@dataclass(frozen=True)
class ItemDetail(Item):
    """Everything the info screen shows about one item."""

    overview: str | None = None
    tagline: str | None = None
    genres: list[str] = field(default_factory=list)
    video: str | None = None
    """The main video track, such as "4K HEVC Dolby Vision Profile 8"."""

    audio: str | None = None
    """The default audio track, such as "TrueHD Atmos 7.1"."""

    versions: int = 1
    """How many versions of the file there are, such as 4K and 1080p."""

    @classmethod
    def from_jellyfin(cls, raw: dict[str, Any]) -> "ItemDetail":
        """Build from Jellyfin's full item."""
        streams = raw.get("MediaStreams") or []
        taglines = raw.get("Taglines") or []
        return cls(
            **_item_fields(raw),
            overview=raw.get("Overview") or None,
            tagline=taglines[0] if taglines else None,
            genres=[str(genre) for genre in raw.get("Genres") or []],
            video=_stream_title(streams, "Video"),
            audio=_stream_title(streams, "Audio"),
            versions=max(1, len(raw.get("MediaSources") or [])),
        )


def _item_fields(raw: dict[str, Any]) -> dict[str, Any]:
    """Read the fields every item shares from one of Jellyfin's items."""
    item_id = str(raw.get("Id", ""))
    kind = ITEM_KINDS.get(str(raw.get("Type", "")), "other")
    user_data = raw.get("UserData") or {}
    image_tags = raw.get("ImageTags") or {}
    progress = user_data.get("PlayedPercentage")
    ticks = raw.get("RunTimeTicks")
    score = raw.get("CommunityRating")

    series_id = raw.get("SeriesId")
    poster_tag = image_tags.get("Primary")
    poster_id = item_id
    still = None
    if kind == "episode":
        # An episode's own picture is a wide still; its poster is the show's.
        still = art_url(item_id, "still", poster_tag)
        poster_id, poster_tag = str(series_id or ""), raw.get("SeriesPrimaryImageTag")

    backdrop_tags = raw.get("BackdropImageTags") or []
    backdrop_id = item_id
    if not backdrop_tags:
        backdrop_tags = raw.get("ParentBackdropImageTags") or []
        backdrop_id = str(raw.get("ParentBackdropItemId") or "")

    return {
        "id": item_id,
        "name": str(raw.get("Name", "")),
        "kind": kind,
        "year": raw.get("ProductionYear"),
        "runtime": round(ticks / TICKS_PER_MINUTE) if ticks else None,
        "rating": raw.get("OfficialRating") or None,
        "score": round(float(score), 1) if score else None,
        "played": bool(user_data.get("Played")),
        "progress": round(progress) if progress and 0 < progress < 100 else None,
        "unplayed": user_data.get("UnplayedItemCount") if kind in ("series", "season") else None,
        "subtitle": _episode_label(raw) if kind == "episode" else None,
        "series_id": str(series_id) if series_id else None,
        "poster": art_url(poster_id, "poster", poster_tag),
        "backdrop": art_url(backdrop_id, "backdrop", backdrop_tags[0] if backdrop_tags else None),
        "still": still,
    }


def _episode_label(raw: dict[str, Any]) -> str:
    """Return "Show · S1 E3" for an episode, leaving out whatever is unknown."""
    season, episode = raw.get("ParentIndexNumber"), raw.get("IndexNumber")
    number = " ".join(
        part for part in (f"S{season}" if season is not None else "", f"E{episode}" if episode else "") if part
    )
    return " · ".join(part for part in (raw.get("SeriesName") or "", number) if part)


def _stream_title(streams: list[dict[str, Any]], kind: str) -> str | None:
    """Return the display title of the default (or first) stream of a kind."""
    matching = [stream for stream in streams if stream.get("Type") == kind]
    if not matching:
        return None
    chosen = next((stream for stream in matching if stream.get("IsDefault")), matching[0])
    return chosen.get("DisplayTitle") or None
