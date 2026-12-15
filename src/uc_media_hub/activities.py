"""
The activity file: data/activities.yaml.

Describes the devices the hub may control, named light scenes, bases (what a
group of activities shares, such as the theater's projector and Hyperion) and
the activities themselves. See activities.example.yaml for a full example.

The file is checked whole: a mistake is reported with where it is, and the
last good version keeps running until it's fixed.

:license: MIT, see LICENSE for more details.
"""

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_LOG = logging.getLogger(__name__)

FILE_NAME = "activities.yaml"
MODES = ("dry_run", "live", "off")
DEFAULT_TRIES = 3
DEFAULT_READY_WITHIN = 20
_ID = re.compile(r"^[a-z0-9_]{1,40}$")
_ENTITY = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
_SERVICE = _ENTITY
_MAC = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")
LIGHT_SETTINGS = ("brightness", "kelvin", "transition")


class _Loader(yaml.SafeLoader):  # pylint: disable=too-many-ancestors
    """
    Safe YAML, where only true and false are true and false.

    Plain YAML also reads on, off, yes and no as true or false, which would turn
    a device's `on:` and `off:` settings, and states such as "on", into booleans.
    """


_Loader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:bool"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)


def load_yaml(text: str) -> Any:
    """Read YAML the way the activity file means it: on and off stay words."""
    return yaml.load(text, Loader=_Loader)  # nosec B506: _Loader is a SafeLoader


@dataclass(frozen=True)
class Device:
    """Something the hub may turn on, wake or turn off."""

    id: str
    entity: str | None
    """The Home Assistant entity whose state says whether it's ready, and that turns it on and off by default."""

    on: str | None = None
    """A Home Assistant service that turns it on, instead of the entity's own turn-on."""

    off: str | None = None
    """A Home Assistant service that turns it off, instead of the entity's own turn-off."""

    ready_entity: str | None = None
    ready_state: str | None = None
    """When set, ready means ready_entity is in ready_state; otherwise, that the entity is on."""

    wake_on_lan: str | None = None
    """A network card to wake, instead of turning the entity on."""

    tries: int = DEFAULT_TRIES
    ready_within: int = DEFAULT_READY_WITHIN
    """Seconds to wait for it to be ready after each try."""

    after: str | None = None
    """Another device that must be ready before this one starts."""

    @property
    def watched_entity(self) -> str | None:
        """Return the entity whose state shows whether the device is ready."""
        return self.ready_entity or self.entity


@dataclass(frozen=True)
class LightSetting:
    """One light in a scene, and how to set it."""

    entity: str
    brightness: int | None = None
    kelvin: int | None = None
    transition: float | None = None


@dataclass(frozen=True)
class Base:
    """What a group of activities shares: devices, and what happens from cold and on turning off."""

    id: str
    devices: tuple[str, ...]
    cold_when_off: str
    """The device that, when off, means the room is starting from cold."""

    cold_before: str | None = None
    cold_after: str | None = None
    off_before: str | None = None
    off_wait: int = 0
    off_after_turn_off: tuple[str, ...] = ()


@dataclass(frozen=True)
class Activity:
    """One activity: a base, the source to wake and the input to select."""

    id: str
    name: str
    base: str
    source: str
    input_device: str
    input_name: str
    remote_activity: str
    """The Remote activity that starts it, by name."""

    mode: str = "dry_run"


@dataclass
class ActivityConfig:
    """The whole activity file, checked."""

    devices: dict[str, Device] = field(default_factory=dict)
    scenes: dict[str, tuple[LightSetting, ...]] = field(default_factory=dict)
    bases: dict[str, Base] = field(default_factory=dict)
    activities: dict[str, Activity] = field(default_factory=dict)

    def sources_of(self, base_id: str) -> set[str]:
        """Return every device used as a source by the activities on a base."""
        return {a.source for a in self.activities.values() if a.base == base_id}

    def by_remote_activity(self, name: str) -> Activity | None:
        """Return the activity a Remote activity starts, matching its name regardless of case."""
        wanted = name.strip().casefold()
        return next((a for a in self.activities.values() if a.remote_activity.casefold() == wanted), None)

    def summary(self) -> list[dict[str, Any]]:
        """Return the activities as the hub's page and the UI list them."""
        return [
            {"id": a.id, "name": a.name, "mode": a.mode, "remote_activity": a.remote_activity, "source": a.source}
            for a in self.activities.values()
        ]


class ActivityFileError(ValueError):
    """The activity file has mistakes; each line says where and what."""

    def __init__(self, problems: list[str]) -> None:
        """Keep every problem found, not just the first."""
        super().__init__("; ".join(problems))
        self.problems = problems


class ActivityFile:  # pylint: disable=too-few-public-methods
    """Reads data/activities.yaml, and again whenever it changes."""

    def __init__(self, data_dir: Path) -> None:
        """Read the file, if there is one."""
        self.path = data_dir / FILE_NAME
        self.config = ActivityConfig()
        self.problems: list[str] = []
        self._stamp: tuple[float, int] | None = None
        self.reload_if_changed()

    def reload_if_changed(self) -> bool:
        """Read the file again if it changed since the last read; return whether anything changed."""
        try:
            stat = self.path.stat()
            stamp: tuple[float, int] | None = (stat.st_mtime, stat.st_size)
        except FileNotFoundError:
            stamp = None
        if stamp == self._stamp:
            return False
        self._stamp = stamp
        if stamp is None:
            self.config, self.problems = ActivityConfig(), []
            _LOG.info("No %s yet; copy activities.example.yaml to start", self.path)
            return True
        try:
            raw = load_yaml(self.path.read_text(encoding="utf-8")) or {}
            self.config, self.problems = parse(raw), []
            _LOG.info("Read %d activities from %s", len(self.config.activities), self.path)
        except yaml.YAMLError as err:
            self.problems = [f"Not valid YAML: {err}"]
        except ActivityFileError as err:
            self.problems = err.problems
        except OSError as err:
            self.problems = [f"Could not read {self.path}: {err}"]
        if self.problems:
            _LOG.warning("%s has mistakes; keeping the last good version: %s", self.path, "; ".join(self.problems))
        return True


def parse(raw: Any) -> ActivityConfig:
    """
    Check the file's contents and build the configuration.

    :raises ActivityFileError: with every mistake found
    """
    if not isinstance(raw, dict):
        raise ActivityFileError(["The file must have devices, scenes, bases and activities sections"])
    problems: list[str] = []
    config = ActivityConfig()
    config.devices = _devices(_section(raw, "devices", problems), problems)
    config.scenes = _scenes(_section(raw, "scenes", problems), problems)
    config.bases = _bases(_section(raw, "bases", problems), config, problems)
    config.activities = _activities(_section(raw, "activities", problems), config, problems)
    _Check("The file", problems).unknown(raw, ("devices", "scenes", "bases", "activities"))
    if problems:
        raise ActivityFileError(problems)
    return config


class _Check:
    """Checks one part of the file, adding what's wrong to the shared list of problems."""

    def __init__(self, where: str, problems: list[str]) -> None:
        self.where = where
        self.problems = problems

    def fail(self, message: str) -> None:
        """Note a problem with this part."""
        self.problems.append(f"{self.where}{message}")

    def text(self, raw: dict[str, Any], key: str, pattern: re.Pattern[str], what: str) -> str | None:
        """Return an optional setting that must match a pattern, such as an entity id."""
        value = raw.get(key)
        if value is None:
            return None
        if not pattern.match(str(value)):
            self.fail(f".{key} must be {what}, not {value!r}")
            return None
        return str(value)

    def number(self, raw: dict[str, Any], key: str, default: Any, limits: tuple[float, float]) -> Any:
        """Return a number setting within limits, or the default when it's missing or wrong."""
        value = raw.get(key, default)
        if value is None:
            return None
        low, high = limits
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            self.fail(f".{key} must be a number from {low:g} to {high:g}, not {value!r}")
            return default
        return value

    def known(self, kind: str, name: Any, known: dict[str, Any], key: str) -> None:
        """Check that a setting names something defined elsewhere in the file."""
        if name not in known:
            self.fail(f".{key} names {name!r}, which isn't a {kind}")

    def unknown(self, raw: dict[str, Any], allowed: tuple[str, ...]) -> None:
        """Note any settings this part doesn't have."""
        extra = [str(key) for key in raw if key not in allowed]
        if extra:
            self.fail(": unknown setting(s) " + ", ".join(extra) + "; allowed: " + ", ".join(allowed))


def _section(raw: dict[str, Any], name: str, problems: list[str]) -> dict[str, Any]:
    section = raw.get(name) or {}
    if not isinstance(section, dict):
        problems.append(f"{name} must be a list of named entries")
        return {}
    for key in section:
        if not isinstance(key, str) or not _ID.match(key):
            problems.append(f"{name}: {key!r} must be lowercase letters, digits and underscores")
    return {k: v for k, v in section.items() if isinstance(k, str) and _ID.match(k)}


def _devices(section: dict[str, Any], problems: list[str]) -> dict[str, Device]:
    devices: dict[str, Device] = {}
    for device_id, raw in section.items():
        check = _Check(f"devices.{device_id}", problems)
        if not isinstance(raw, dict):
            check.fail(" must have settings, such as entity")
            continue
        check.unknown(raw, ("entity", "on", "off", "ready", "wake", "tries", "ready_within", "after"))
        entity = check.text(raw, "entity", _ENTITY, "an entity id such as media_player.projector")
        ready_entity, ready_state = _ready_setting(raw.get("ready"), check)
        mac = _wake_setting(raw.get("wake"), check)
        if not (raw.get("entity") or ready_entity):
            check.fail(" needs an entity, or a ready entity, so the hub can see its state")
        on = check.text(raw, "on", _SERVICE, "a service such as rest_command.ps5_wakeup")
        if not (raw.get("entity") or raw.get("on") or raw.get("wake")):
            check.fail(" needs an entity, an on service or a wake, so the hub can turn it on")
        devices[device_id] = Device(
            id=device_id,
            entity=entity,
            on=on,
            off=check.text(raw, "off", _SERVICE, "a service such as rest_command.ps5_standby"),
            ready_entity=ready_entity,
            ready_state=ready_state,
            wake_on_lan=mac,
            tries=check.number(raw, "tries", DEFAULT_TRIES, (1, 10)),
            ready_within=check.number(raw, "ready_within", DEFAULT_READY_WITHIN, (1, 300)),
            after=str(raw["after"]) if raw.get("after") else None,
        )
    for device in devices.values():
        if device.after:
            _Check(f"devices.{device.id}", problems).known("device", device.after, devices, "after")
    return devices


def _ready_setting(ready: Any, check: _Check) -> tuple[str | None, str | None]:
    """Read a device's ready: {entity: sensor.x, state: "on"}."""
    if not ready:
        return None, None
    if not isinstance(ready, dict) or not _ENTITY.match(str(ready.get("entity", ""))) or "state" not in ready:
        check.fail('.ready must be {entity: sensor.x, state: "on"}')
        return None, None
    return str(ready["entity"]), str(ready["state"])


def _wake_setting(wake: Any, check: _Check) -> str | None:
    """Read a device's wake: {wake_on_lan: "AA:BB:CC:DD:EE:FF"}, as an upper-case MAC address."""
    if not wake:
        return None
    mac = str(wake.get("wake_on_lan", "")) if isinstance(wake, dict) else ""
    if not _MAC.match(mac):
        check.fail('.wake must be {wake_on_lan: "AA:BB:CC:DD:EE:FF"}')
        return None
    return mac.replace("-", ":").upper()


def _scenes(section: dict[str, Any], problems: list[str]) -> dict[str, tuple[LightSetting, ...]]:
    scenes: dict[str, tuple[LightSetting, ...]] = {}
    for scene_id, raw in section.items():
        if not isinstance(raw, list) or not raw:
            problems.append(f"scenes.{scene_id} must be a list of lights, such as - {{light: light.theater}}")
            continue
        lights = []
        for index, entry in enumerate(raw, start=1):
            check = _Check(f"scenes.{scene_id}, light {index}", problems)
            if not isinstance(entry, dict) or not _ENTITY.match(str(entry.get("light", ""))):
                check.fail(": needs light: light.name")
                continue
            check.unknown(entry, ("light",) + LIGHT_SETTINGS)
            lights.append(
                LightSetting(
                    entity=str(entry["light"]),
                    brightness=check.number(entry, "brightness", None, (1, 100)),
                    kelvin=check.number(entry, "kelvin", None, (1000, 10000)),
                    transition=check.number(entry, "transition", None, (0, 300)),
                )
            )
        scenes[scene_id] = tuple(lights)
    return scenes


def _bases(section: dict[str, Any], config: ActivityConfig, problems: list[str]) -> dict[str, Base]:
    bases: dict[str, Base] = {}
    for base_id, raw in section.items():
        check = _Check(f"bases.{base_id}", problems)
        if not isinstance(raw, dict):
            check.fail(" must have devices")
            continue
        bases[base_id] = _base(base_id, raw, config, check)
    return bases


def _base(base_id: str, raw: dict[str, Any], config: ActivityConfig, check: _Check) -> Base:
    """Read one base: its devices, how it starts from cold, and how it turns off."""
    check.unknown(raw, ("devices", "from_cold", "off"))
    devices = raw.get("devices") or []
    if not isinstance(devices, list) or not devices:
        check.fail(".devices must list at least one device")
        devices = []
    for device in devices:
        check.known("device", device, config.devices, "devices")
    cold = _part(raw, "from_cold", ("when_off", "before", "after"), check)
    off = _part(raw, "off", ("before", "after"), check)
    when_off = str(cold.get("when_off") or (devices[0] if devices else ""))
    if devices:
        check.known("device", when_off, config.devices, "from_cold.when_off")
    for key, name in (("from_cold.before", cold.get("before")), ("from_cold.after", cold.get("after"))):
        if name:
            check.known("scene", name, config.scenes, key)
    if off.get("before"):
        check.known("scene", off["before"], config.scenes, "off.before")
    wait, turn_off = _off_after(off.get("after"), check)
    return Base(
        id=base_id,
        devices=tuple(str(d) for d in devices),
        cold_when_off=when_off,
        cold_before=cold.get("before"),
        cold_after=cold.get("after"),
        off_before=off.get("before"),
        off_wait=wait,
        off_after_turn_off=turn_off,
    )


def _part(raw: dict[str, Any], key: str, allowed: tuple[str, ...], check: _Check) -> dict[str, Any]:
    """Read a base's from_cold or off part."""
    part = raw.get(key) or {}
    if not isinstance(part, dict):
        check.fail(f".{key} must have settings")
        return {}
    _Check(f"{check.where}.{key}", check.problems).unknown(part, allowed)
    return part


def _off_after(after: Any, check: _Check) -> tuple[int, tuple[str, ...]]:
    """Read a base's off.after: {wait: 50, turn_off: [light.theater]}."""
    after = after or {}
    if not isinstance(after, dict):
        check.fail(".off.after must be {wait: 50, turn_off: [light.theater]}")
        return 0, ()
    turn_off = after.get("turn_off") or []
    if not isinstance(turn_off, list) or not all(_ENTITY.match(str(entity)) for entity in turn_off):
        check.fail(".off.after.turn_off must list entity ids")
        turn_off = []
    wait = _Check(f"{check.where}.off.after", check.problems).number(after, "wait", 0, (0, 3600)) or 0
    return wait, tuple(str(entity) for entity in turn_off)


def _activities(section: dict[str, Any], config: ActivityConfig, problems: list[str]) -> dict[str, Activity]:
    activities: dict[str, Activity] = {}
    for activity_id, raw in section.items():
        check = _Check(f"activities.{activity_id}", problems)
        if not isinstance(raw, dict):
            check.fail(" must have a base, a source and an input")
            continue
        check.unknown(raw, ("name", "base", "source", "input", "remote_activity", "mode"))
        base, source = str(raw.get("base", "")), str(raw.get("source", ""))
        check.known("base", base, config.bases, "base")
        check.known("device", source, config.devices, "source")
        chosen = raw.get("input") or {}
        if not isinstance(chosen, dict) or len(chosen) != 1:
            check.fail(".input must be one device and its input, such as {hyperion: CoreElec}")
            chosen = {"": ""}
        input_device, input_name = next(iter(chosen.items()))
        if input_device:
            check.known("device", input_device, config.devices, "input")
        mode = str(raw.get("mode", "dry_run"))
        if mode not in MODES:
            check.fail(".mode must be " + ", ".join(MODES))
        name = str(raw.get("name") or activity_id)
        activities[activity_id] = Activity(
            id=activity_id,
            name=name,
            base=base,
            source=source,
            input_device=str(input_device),
            input_name=str(input_name),
            remote_activity=str(raw.get("remote_activity") or name),
            mode=mode,
        )
    return activities
