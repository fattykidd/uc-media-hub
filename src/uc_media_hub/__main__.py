"""
Start the hub: python -m uc_media_hub, or the uc-media-hub command.

:license: MIT, see LICENSE for more details.
"""

import logging
import sys

from aiohttp import web

from uc_media_hub import __version__
from uc_media_hub.api import create_app
from uc_media_hub.config import ConfigError, Settings

_LOG = logging.getLogger("uc_media_hub")


def main() -> None:
    """Read the settings and serve the hub until stopped."""
    try:
        settings = Settings.from_env()
    except ConfigError as err:
        logging.basicConfig(format="%(levelname)s: %(message)s")
        _LOG.error("%s. See .env.example for the settings.", err)
        sys.exit(2)

    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    _LOG.info("uc-media-hub %s, using Jellyfin at %s as %s", __version__, settings.jellyfin_url, settings.jellyfin_user)

    web.run_app(create_app(settings), port=settings.port, print=None)


if __name__ == "__main__":
    main()
