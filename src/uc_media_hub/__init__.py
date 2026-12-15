"""
uc-media-hub: the media side of a custom Unfolded Circle Remote UI.

Reads libraries and artwork from Jellyfin and serves them to the Remote,
with pictures already sized for its screen.

:license: MIT, see LICENSE for more details.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("uc-media-hub")
except PackageNotFoundError:  # running from a source checkout that is not installed
    __version__ = "0.0.0"
