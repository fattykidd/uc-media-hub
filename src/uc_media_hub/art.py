"""
Artwork sized for the Remote, cached on disk.

Jellyfin crops and scales each picture to an exact size the first time it is
asked for; the result is kept under HUB_DATA/art, so later requests never
reach Jellyfin. A picture's tag changes when its artwork changes in Jellyfin,
which makes the old cached copy unused rather than stale.

:license: MIT, see LICENSE for more details.
"""

import asyncio
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from uc_media_hub.jellyfin import JellyfinClient

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Preset:
    """One picture size the Remote uses."""

    image_type: str
    width: int
    height: int


PRESETS = {
    "poster": Preset("Primary", 240, 360),
    "poster-large": Preset("Primary", 480, 720),
    "backdrop": Preset("Backdrop", 960, 540),
    "still": Preset("Primary", 480, 270),
}
"""
The sizes served. The Remote's screen is 480 pixels wide: small posters fill a
two-column wall, large ones the info screen, stills and backdrops the width.
"""

MAX_PARALLEL_FETCHES = 4
"""How many pictures are fetched from Jellyfin at once, so a fast scroll can't flood it."""

_ID = re.compile(r"^[0-9a-fA-F-]{32,36}$")
_TAG = re.compile(r"^[0-9A-Za-z_-]{1,64}$")


class ArtCache:
    """Pictures from Jellyfin, at the Remote's sizes, kept on disk."""

    def __init__(self, client: JellyfinClient, data_dir: Path) -> None:
        """Keep pictures under data_dir/art."""
        self._client = client
        self._root = data_dir / "art"
        self._slots = asyncio.Semaphore(MAX_PARALLEL_FETCHES)
        self._in_flight: dict[Path, asyncio.Task[bytes | None]] = {}

    @staticmethod
    def valid(item_id: str, preset: str, tag: str) -> bool:
        """Tell whether a request names a real preset and safe ids, before anything touches the disk."""
        return preset in PRESETS and bool(_ID.match(item_id)) and bool(_TAG.match(tag))

    async def get(self, item_id: str, preset: str, tag: str) -> bytes | None:
        """
        Return the picture as JPEG, from the cache or from Jellyfin; None when the item has none.

        Callers check valid() first.

        :raises JellyfinError: Jellyfin could not be reached
        """
        path = self._root / item_id[:2] / f"{item_id}-{preset}-{tag}.jpg"
        if path.is_file():
            return await asyncio.to_thread(path.read_bytes)

        task = self._in_flight.get(path)
        if task is None:
            task = asyncio.create_task(self._fetch(item_id, PRESETS[preset], tag, path))
            self._in_flight[path] = task
            task.add_done_callback(lambda _: self._in_flight.pop(path, None))
        return await asyncio.shield(task)

    async def _fetch(self, item_id: str, preset: Preset, tag: str, path: Path) -> bytes | None:
        """Fetch a picture from Jellyfin, a few at a time, and keep it."""
        async with self._slots:
            image = await self._client.image(item_id, preset.image_type, preset.width, preset.height, tag)
        if image:
            await asyncio.to_thread(_write_file, path, image)
            _LOG.debug("Cached %s", path.name)
        return image


def _write_file(path: Path, data: bytes) -> None:
    """Write a file whole, so a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    partial.write_bytes(data)
    partial.replace(path)
