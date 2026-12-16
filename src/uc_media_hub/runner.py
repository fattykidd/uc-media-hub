"""
Runs activities: works out the steps from Home Assistant's states, and reports them.

This version runs every activity as a dry run, whatever its mode: it works
out each step (what's already right, what it would turn on, wake, switch or
dim) and reports the whole plan on the automation topic, without touching a
device. Live runs build on the same plan.

:license: MIT, see LICENSE for more details.
"""

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from uc_media_hub.activities import Activity, ActivityConfig, ActivityFile, Base, Device, LightSetting
from uc_media_hub.events import EventBus

_LOG = logging.getLogger(__name__)

KEPT_RUNS = 20
"""How many past runs the automation topic keeps, newest first."""

SWITCH_GRACE_SECONDS = 4.0
"""
How long an activity's turn-off waits for another activity to start.

Switching activities on the Remote turns the old one off and the new one on;
within this window the hub treats it as a switch, so the room isn't shut down.
"""

FILE_CHECK_SECONDS = 5
NOT_READY = ("off", "standby", "unavailable", "unknown")
"""Home Assistant states that mean a device isn't on."""

WOULD_DO, SKIPPED, PROBLEM = "would do", "skipped", "problem"


@dataclass
class Step:
    """One step of a run, and what became of it."""

    step: str
    result: str
    note: str = ""


@dataclass
class Run:
    """One run of an activity: starting it, or turning it off."""

    activity: str
    name: str
    action: str
    """start or off."""

    mode: str
    trigger: str
    started_at: str = field(default_factory=lambda: _now())  # pylint: disable=unnecessary-lambda
    state: str = "done"
    steps: list[Step] = field(default_factory=list)

    def add(self, step: str, result: str, note: str = "") -> None:
        """Add a step; a problem marks the whole run."""
        self.steps.append(Step(step, result, note))
        if result == PROBLEM:
            self.state = "problems"

    def to_dict(self) -> dict[str, Any]:
        """Return the run as JSON-ready data."""
        return asdict(self)


class ActivityRunner:
    """Reads the activity file, plans runs from device states, and reports them on the automation topic."""

    def __init__(
        self, file: ActivityFile, bus: EventBus, states: Callable[[], dict[str, dict[str, Any]] | None]
    ) -> None:
        """
        Set up; nothing runs until asked.

        states returns Home Assistant's current entity states, or None when Home
        Assistant isn't connected.
        """
        self._file = file
        self._bus = bus
        self._states = states
        self._runs: deque[dict[str, Any]] = deque(maxlen=KEPT_RUNS)
        self._pending_off: dict[str, asyncio.TimerHandle] = {}
        self._remote_names: list[str] | None = None
        self._last_start: tuple[str, float] | None = None
        """The activity the Remote last started, and when (loop time)."""
        bus.set_snapshot("automation", self.state)

    def state(self) -> dict[str, Any]:
        """Return the automation topic's state: the activities, any file problems, and the latest runs."""
        activities = self._file.config.summary()
        if self._remote_names is not None:
            on_remote = {name.strip().casefold() for name in self._remote_names}
            for activity in activities:
                activity["on_remote"] = activity["remote_activity"].casefold() in on_remote
        return {
            "activities": activities,
            "problems": list(self._file.problems),
            "runs": list(self._runs),
        }

    def set_remote_activities(self, names: list[str] | None) -> None:
        """Note the Remote's activity names, so the page can show whether each activity's remote_activity exists."""
        names = sorted(names) if names is not None else None
        if names != self._remote_names:
            self._remote_names = names
            self._bus.publish("automation", {"file": True} | self.state())

    async def watch_file(self) -> None:
        """Check the activity file every few seconds, and report when it changed."""
        while True:
            await asyncio.sleep(FILE_CHECK_SECONDS)
            if self._file.reload_if_changed():
                self._bus.publish("automation", {"file": True} | self.state())

    # =========================================================================
    # Starting runs
    # =========================================================================

    def run(self, activity_id: str, action: str, trigger: str) -> dict[str, Any]:
        """
        Run an activity's start or off, and report it.

        :raises KeyError: no activity has that id
        """
        activity = self._file.config.activities[activity_id]
        run = Run(activity.id, activity.name, action, "dry_run", trigger)
        if activity.mode == "live":
            run.add("live mode", SKIPPED, "live runs come in the next version; this is a dry run")
        self._plan(run, activity)
        report = run.to_dict()
        self._runs.appendleft(report)
        self._bus.publish("automation", {"run": report})
        _LOG.info(
            "Dry run: %s %s (%s): %s",
            action,
            activity.name,
            trigger,
            "; ".join(f"{s.step}: {s.result}" for s in run.steps),
        )
        return report

    def remote_activity_changed(self, name: str, state: str) -> None:
        """
        Act on a Remote activity turning on or off.

        A turn-off next to another activity's start is a switch, whichever the Remote
        reports first: the new activity's start handles the change instead. So a
        turn-off waits briefly in case a start follows, and one that comes just after
        a start is a switch at once.
        """
        activity = self._file.config.by_remote_activity(name)
        if state not in ("ON", "OFF"):
            return
        if activity is None:
            if self._file.config.activities:
                _LOG.info("No activity in the activity file has remote_activity %r; nothing to do", name)
            return
        if activity.mode == "off":
            _LOG.info("%s is set to mode off; not following the Remote", activity.name)
            return
        loop = asyncio.get_running_loop()
        if state == "ON":
            for handle in self._pending_off.values():
                handle.cancel()
            self._pending_off.clear()
            self._last_start = (activity.id, loop.time())
            self.run(activity.id, "start", f"Remote: {name}")
        elif state == "OFF":
            started = self._last_start
            if started and started[0] != activity.id and loop.time() - started[1] < SWITCH_GRACE_SECONDS:
                _LOG.info("%s turned off as another activity started: a switch, not a shutdown", activity.name)
                return
            self._pending_off[activity.id] = loop.call_later(
                SWITCH_GRACE_SECONDS, self._off_after_grace, activity.id, name
            )

    def _off_after_grace(self, activity_id: str, name: str) -> None:
        self._pending_off.pop(activity_id, None)
        if activity_id in self._file.config.activities:
            self.run(activity_id, "off", f"Remote: {name}")

    # =========================================================================
    # Planning
    # =========================================================================

    def _plan(self, run: Run, activity: Activity) -> None:
        """Work out every step of a run from the devices' current states."""
        states = self._states()
        if states is None:
            run.add("read device states", PROBLEM, "Home Assistant isn't connected, so nothing could be checked")
            return
        config = self._file.config
        base = config.bases[activity.base]
        if run.action == "start":
            _plan_start(run, activity, base, config, states)
        else:
            _plan_off(run, base, config, states)


def _plan_start(run: Run, activity: Activity, base: Base, config: ActivityConfig, states: dict[str, Any]) -> None:
    """Plan starting an activity: lights from cold, devices on, source awake, old sources asleep, input, lights."""
    devices = config.devices
    cold_device = devices[base.cold_when_off]
    cold = _ready(cold_device, states) is False
    if base.cold_before:
        if cold:
            run.add(f"lights: {base.cold_before}", WOULD_DO, _scene_note(config.scenes[base.cold_before]))
        else:
            run.add(f"lights: {base.cold_before}", SKIPPED, f"{cold_device.id} is already on, not starting from cold")

    for device_id in base.devices:
        _plan_on(run, devices[device_id], states, f"turn on {device_id}")

    source = devices[activity.source]
    _plan_on(run, source, states, f"wake {source.id}")

    for other_id in sorted(config.sources_of(base.id) - {activity.source} - set(base.devices)):
        if _ready(devices[other_id], states):
            run.add(f"put {other_id} to sleep", WOULD_DO, f"{other_id} is on, and {activity.name} doesn't use it")

    _plan_input(run, activity, devices, states)

    if base.cold_after:
        if cold:
            note = f"once {cold_device.id} is on: " + _scene_note(config.scenes[base.cold_after])
            run.add(f"lights: {base.cold_after}", WOULD_DO, note)
        else:
            run.add(f"lights: {base.cold_after}", SKIPPED, "not starting from cold")


def _plan_off(run: Run, base: Base, config: ActivityConfig, states: dict[str, Any]) -> None:
    """Plan turning the room off: lights to leave by, every device and source off, then the lights after a wait."""
    devices = config.devices
    if base.off_before:
        run.add(f"lights: {base.off_before}", WOULD_DO, _scene_note(config.scenes[base.off_before]))
    to_turn_off = list(base.devices) + sorted(config.sources_of(base.id) - set(base.devices))
    for device_id in to_turn_off:
        device = devices[device_id]
        ready = _ready(device, states)
        how = device.off or (f"{device.entity} off" if device.entity else "")
        if ready is None:
            run.add(f"turn off {device_id}", PROBLEM, _missing_note(device))
        elif not ready:
            run.add(f"turn off {device_id}", SKIPPED, "already off")
        elif not how:
            run.add(f"turn off {device_id}", PROBLEM, "has no entity or off service to turn it off with")
        else:
            run.add(f"turn off {device_id}", WOULD_DO, f"{how}; checks it went off, up to {device.tries} tries")
    if base.off_after_turn_off:
        lights = ", ".join(base.off_after_turn_off)
        run.add(f"turn off {lights}", WOULD_DO, f"after {base.off_wait} s")


def _plan_on(run: Run, device: Device, states: dict[str, Any], step: str) -> None:
    """Plan turning on or waking one device."""
    ready = _ready(device, states)
    if ready is None:
        run.add(step, PROBLEM, _missing_note(device))
    elif ready:
        run.add(step, SKIPPED, "already on")
    else:
        if device.wake_on_lan:
            how = f"Wake-on-LAN to {device.wake_on_lan}"
        elif device.on:
            how = device.on
        else:
            how = f"{device.entity} on"
        wait = f"after {device.after} is on; " if device.after else ""
        note = f"{wait}{how}; waits up to {device.ready_within} s for it, up to {device.tries} tries"
        run.add(step, WOULD_DO, note)


def _plan_input(run: Run, activity: Activity, devices: dict[str, Device], states: dict[str, Any]) -> None:
    """Plan selecting the activity's input, unless it's already selected."""
    if not activity.input_device:
        return
    switcher = devices[activity.input_device]
    step = f"select {activity.input_name} on {switcher.id}"
    current = (states.get(switcher.entity or "") or {}).get("attributes", {}).get("source")
    if current == activity.input_name and _ready(switcher, states):
        run.add(step, SKIPPED, f"{switcher.id} is already on {activity.input_name}")
        return
    sources = (states.get(switcher.entity or "") or {}).get("attributes", {}).get("source_list")
    if isinstance(sources, list) and activity.input_name not in sources:
        run.add(
            step, PROBLEM, f"{switcher.id} has no input named {activity.input_name!r}; it has: " + ", ".join(sources)
        )
        return
    run.add(step, WOULD_DO, f"once {switcher.id} is on and {activity.source} is ready")


def _ready(device: Device, states: dict[str, Any]) -> bool | None:
    """Tell whether a device is on and ready; None when Home Assistant doesn't know its entity."""
    entity = device.watched_entity
    state = states.get(entity or "")
    if state is None:
        return None
    if device.ready_state is not None:
        return str(state.get("state")) == device.ready_state
    return str(state.get("state")) not in NOT_READY


def _missing_note(device: Device) -> str:
    return f"Home Assistant has no entity {device.watched_entity}: check its name in the activity file"


def _scene_note(lights: tuple[LightSetting, ...]) -> str:
    """Describe a scene in a few words, such as "light.theater 30% 2755 K over 5 s"."""
    parts = []
    for light in lights:
        settings = [
            f"{light.brightness}%" if light.brightness is not None else "",
            f"{light.kelvin} K" if light.kelvin is not None else "",
            f"over {light.transition:g} s" if light.transition else "",
        ]
        parts.append(" ".join([light.entity] + [s for s in settings if s]))
    return ", ".join(parts)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
