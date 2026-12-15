"""
Settings, read from environment variables (the .env file in Docker).

:license: MIT, see LICENSE for more details.
"""

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PORT = 9200
DEFAULT_DATA = "/data"


class ConfigError(ValueError):
    """A required setting is missing or not valid."""


@dataclass(frozen=True)
class Settings:
    """Everything the hub needs to start."""

    jellyfin_url: str
    """Jellyfin server address, e.g. http://192.168.50.148:8096."""

    jellyfin_api_key: str
    """API key from Jellyfin's dashboard."""

    jellyfin_user: str
    """The Jellyfin user whose libraries and watched status the hub shows."""

    port: int = DEFAULT_PORT
    """Port the hub listens on."""

    data_dir: Path = Path(DEFAULT_DATA)
    """Where cached artwork is kept."""

    log_level: str = "INFO"
    """DEBUG, INFO, WARNING or ERROR."""

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        """
        Read the settings from the environment.

        :raises ConfigError: a required setting is missing or not valid
        """
        env = dict(os.environ) if env is None else env
        missing = [
            name for name in ("JELLYFIN_URL", "JELLYFIN_API_KEY", "JELLYFIN_USER") if not env.get(name, "").strip()
        ]
        if missing:
            label = "Missing settings" if len(missing) > 1 else "Missing setting"
            raise ConfigError(label + ": " + ", ".join(missing))

        url = env["JELLYFIN_URL"].strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            raise ConfigError(f"JELLYFIN_URL must start with http:// or https://, got {url!r}")

        raw_port = env.get("HUB_PORT", str(DEFAULT_PORT))
        try:
            port = int(raw_port)
        except ValueError as err:
            raise ConfigError(f"HUB_PORT must be a number, got {raw_port!r}") from err
        if not 1 <= port <= 65535:
            raise ConfigError(f"HUB_PORT must be between 1 and 65535, got {port}")

        log_level = env.get("LOG_LEVEL", "INFO").strip().upper() or "INFO"
        if log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
            raise ConfigError(f"LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR, got {log_level!r}")

        return cls(
            jellyfin_url=url,
            jellyfin_api_key=env["JELLYFIN_API_KEY"].strip(),
            jellyfin_user=env["JELLYFIN_USER"].strip(),
            port=port,
            data_dir=Path(env.get("HUB_DATA", DEFAULT_DATA)),
            log_level=log_level,
        )
