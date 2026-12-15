"""
Keeping a connection open: the hub's connections to Jellyfin, Home Assistant and the Remote all use this.

:license: MIT, see LICENSE for more details.
"""

import asyncio
from collections.abc import Awaitable, Callable

import aiohttp

NETWORK_ERRORS: tuple[type[BaseException], ...] = (aiohttp.ClientError, TimeoutError, OSError)
"""Failures that mean the other end can't be reached right now."""


async def stay_connected(
    follow: Callable[[], Awaitable[None]],
    on_lost: Callable[[BaseException | None], None],
    waits: tuple[float, ...],
    errors: tuple[type[BaseException], ...],
) -> None:
    """
    Run follow() for good, starting it again whenever it ends.

    follow() connects and returns when the connection ends. on_lost() hears why
    each time: the error, or None when the other end simply closed. The waits
    between attempts grow along `waits`, the last repeating, and start over
    after a connection that worked.
    """
    failures = 0
    while True:
        try:
            await follow()
            failures = 0
            on_lost(None)
        except errors + NETWORK_ERRORS as err:
            on_lost(err)
        await asyncio.sleep(waits[min(failures, len(waits) - 1)])
        failures += 1
