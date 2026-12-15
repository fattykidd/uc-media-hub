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

    ha_url: str = ""
    """Home Assistant address, e.g. http://192.168.50.10:8123; empty leaves Home Assistant out."""

    ha_token: str = ""
    """A long-lived access token from Home Assistant."""

    ha_media_players: tuple[str, ...] = ()
    """The Home Assistant media players shown in now playing; empty means all of them."""

    remote_host: str = ""
    """The Remote's address, e.g. 192.168.50.52; empty leaves activities out."""

    remote_pin: str = ""
    """The Remote's web configurator PIN, used once to make the hub's API key."""

    @property
    def remote_enabled(self) -> bool:
        """Tell whether the Remote is set up."""
        return bool(self.remote_host)

    @property
    def ha_enabled(self) -> bool:
        """Tell whether Home Assistant is set up."""
        return bool(self.ha_url and self.ha_token)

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

        ha_url = env.get("HA_URL", "").strip().rstrip("/")
        ha_token = env.get("HA_TOKEN", "").strip()
        if ha_url and not ha_url.startswith(("http://", "https://")):
            raise ConfigError(f"HA_URL must start with http:// or https://, got {ha_url!r}")
        if bool(ha_url) != bool(ha_token):
            raise ConfigError("Home Assistant needs both HA_URL and HA_TOKEN, or neither")
        remote_host = env.get("REMOTE_HOST", "").strip().removeprefix("http://").rstrip("/")
        players = tuple(name.strip() for name in env.get("HA_MEDIA_PLAYERS", "").split(",") if name.strip())

        return cls(
            jellyfin_url=url,
            jellyfin_api_key=env["JELLYFIN_API_KEY"].strip(),
            jellyfin_user=env["JELLYFIN_USER"].strip(),
            port=port,
            data_dir=Path(env.get("HUB_DATA", DEFAULT_DATA)),
            log_level=log_level,
            ha_url=ha_url,
            ha_token=ha_token,
            ha_media_players=players,
            remote_host=remote_host,
            remote_pin=env.get("REMOTE_PIN", "").strip(),
        )
