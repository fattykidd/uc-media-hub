"""
Activities: reading the file, and planning dry runs from Home Assistant's states.

:license: MIT, see LICENSE for more details.
"""

# pytest passes fixtures in by the name they are defined under.
# pylint: disable=redefined-outer-name

import asyncio
import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.test_live import receive, request
from uc_media_hub import runner as runner_module
from uc_media_hub.activities import ActivityFile
from uc_media_hub.events import EventBus
from uc_media_hub.runner import ActivityRunner

EXAMPLE = Path(__file__).parent.parent / "activities.example.yaml"


def ha_state(state: str, **attributes: Any) -> dict[str, Any]:
    return {"state": state, "attributes": attributes}


def theater(projector: str = "off", hyperion: str = "off", source: str = "HDMI 1", **others: str) -> dict[str, Any]:
    """Home Assistant's states for the theater."""
    states = {
        "media_player.sony_projector": ha_state(projector),
        "media_player.hyperion_apr_16": ha_state(
            hyperion, source=source, source_list=["CoreElec", "Playstation 5", "Apple TV 4K", "HDMI 1"]
        ),
        "media_player.jellyelec": ha_state(others.get("jellyelec", "off")),
        "sensor.ps5_power": ha_state(others.get("ps5", "off")),
        "media_player.apple_tv_4k": ha_state(others.get("apple_tv", "standby")),
    }
    return states


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    shutil.copy(EXAMPLE, tmp_path / "activities.yaml")
    return tmp_path


def make_runner(data_dir: Path, states: dict[str, Any] | None) -> tuple[ActivityRunner, EventBus]:
    bus = EventBus()
    return ActivityRunner(ActivityFile(data_dir), bus, lambda: states), bus


def steps(report: dict[str, Any]) -> dict[str, tuple[str, str]]:
    return {step["step"]: (step["result"], step["note"]) for step in report["steps"]}


def test_example_file_loads(data_dir: Path) -> None:
    runner, _ = make_runner(data_dir, {})
    state = runner.state()
    assert not state["problems"]
    assert [a["name"] for a in state["activities"]] == ["CoreElec", "Playstation", "Apple TV"]
    assert {a["mode"] for a in state["activities"]} == {"dry_run"}


def test_cold_start(data_dir: Path) -> None:
    runner, _ = make_runner(data_dir, theater())
    report = runner.run("coreelec", "start", "test")
    plan = steps(report)
    assert report["mode"] == "dry_run" and report["state"] == "done"
    assert plan["lights: lights_up"][0] == "would do"
    assert "light.theater 100% 6278 K" in plan["lights: lights_up"][1]
    assert plan["turn on projector"][0] == "would do"
    assert plan["turn on hyperion"][0] == "would do"
    assert plan["wake jellyelec"] == (
        "would do",
        "Wake-on-LAN to 90:0E:B3:FD:8D:96; waits up to 20 s for it, up to 3 tries",
    )
    assert plan["select CoreElec on hyperion"][0] == "would do"
    assert plan["lights: lights_down"][0] == "would do"
    assert "over 5 s" in plan["lights: lights_down"][1]
    assert [s["step"] for s in report["steps"]][-1] == "lights: lights_down", "the lights go down last"


def test_switching_from_another_activity(data_dir: Path) -> None:
    runner, _ = make_runner(data_dir, theater("on", "on", "CoreElec", jellyelec="playing"))
    plan = steps(runner.run("playstation", "start", "test"))
    assert plan["lights: lights_up"] == ("skipped", "projector is already on, not starting from cold")
    assert plan["turn on projector"] == ("skipped", "already on")
    assert plan["wake ps5"] == ("would do", "rest_command.ps5_wakeup; waits up to 20 s for it, up to 3 tries")
    assert plan["put jellyelec to sleep"][0] == "would do"
    assert plan["select Playstation 5 on hyperion"][0] == "would do"
    assert plan["lights: lights_down"][0] == "skipped"


def test_already_running(data_dir: Path) -> None:
    runner, _ = make_runner(data_dir, theater("on", "on", "Apple TV 4K", apple_tv="playing"))
    plan = steps(runner.run("apple_tv", "start", "test"))
    assert all(result == "skipped" for result, _ in plan.values()), plan


def test_turning_off(data_dir: Path) -> None:
    runner, _ = make_runner(data_dir, theater("on", "on", "Playstation 5", ps5="on"))
    plan = steps(runner.run("playstation", "off", "test"))
    assert plan["lights: lights_leaving"][0] == "would do"
    assert plan["turn off projector"][0] == "would do"
    assert plan["turn off hyperion"][0] == "would do", "the Hyperion goes off with the rest"
    assert plan["turn off ps5"][0] == "would do" and "rest_command.ps5_standby" in plan["turn off ps5"][1]
    assert plan["turn off jellyelec"] == ("skipped", "already off")
    assert plan["turn off light.theater"] == ("would do", "after 50 s")


def test_problems_are_reported(data_dir: Path) -> None:
    states = theater()
    del states["media_player.jellyelec"]
    runner, _ = make_runner(data_dir, states)
    report = runner.run("coreelec", "start", "test")
    assert report["state"] == "problems"
    assert "no entity media_player.jellyelec" in steps(report)["wake jellyelec"][1]

    runner, _ = make_runner(data_dir, None)
    report = runner.run("coreelec", "start", "test")
    assert "Home Assistant isn't connected" in report["steps"][0]["note"]


def test_unknown_input_is_caught(data_dir: Path) -> None:
    text = (data_dir / "activities.yaml").read_text().replace("{hyperion: CoreElec}", "{hyperion: Coreelec}")
    (data_dir / "activities.yaml").write_text(text)
    runner, _ = make_runner(data_dir, theater("on", "on"))
    plan = steps(runner.run("coreelec", "start", "test"))
    assert plan["select Coreelec on hyperion"][0] == "problem"
    assert "it has: CoreElec" in plan["select Coreelec on hyperion"][1]


def test_file_mistakes_keep_the_last_good_version(data_dir: Path) -> None:
    file = ActivityFile(data_dir)
    assert len(file.config.activities) == 3
    path = data_dir / "activities.yaml"
    path.write_text(path.read_text().replace("base: theater\n    source: ps5", "base: livingroom\n    source: ps5"))
    assert file.reload_if_changed()
    assert file.problems == ["activities.playstation.base names 'livingroom', which isn't a base"]
    assert len(file.config.activities) == 3, "the last good version stays"
    path.write_text("devices: [")
    assert file.reload_if_changed()
    assert file.problems[0].startswith("Not valid YAML")


def test_no_file_means_no_activities(tmp_path: Path) -> None:
    runner, _ = make_runner(tmp_path, {})
    assert runner.state() == {"activities": [], "problems": [], "runs": []}


async def test_remote_switch_is_not_a_shutdown(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner_module, "SWITCH_GRACE_SECONDS", 0.1)
    runner, _ = make_runner(data_dir, theater("on", "on", "CoreElec", jellyelec="playing"))
    runner.remote_activity_changed("Watch CoreElec", "OFF")
    runner.remote_activity_changed("play playstation", "ON")
    await asyncio.sleep(0.2)
    runs = runner.state()["runs"]
    assert [(r["activity"], r["action"]) for r in runs] == [("playstation", "start")], "no full turn-off"
    assert runs[0]["trigger"] == "Remote: play playstation"

    runner.remote_activity_changed("Play Playstation", "OFF")
    await asyncio.sleep(0.2)
    assert (runner.state()["runs"][0]["activity"], runner.state()["runs"][0]["action"]) == ("playstation", "off")

    # The Remote can also report the new activity's start before the old one's turn-off.
    runner.remote_activity_changed("Watch Apple TV", "ON")
    runner.remote_activity_changed("Play Playstation", "ON")
    runner.remote_activity_changed("Watch Apple TV", "OFF")
    await asyncio.sleep(0.2)
    assert [(r["activity"], r["action"]) for r in runner.state()["runs"][:2]] == [
        ("playstation", "start"),
        ("apple_tv", "start"),
    ], "no full turn-off when the start came first"

    runner.remote_activity_changed("Some other activity", "ON")
    assert len(runner.state()["runs"]) == 4, "activities not in the file are ignored"


async def test_run_activity_over_the_live_connection(hub: Any) -> None:
    async with hub.ws_connect("/api/v1/ws") as socket:
        await request(socket, 1, "subscribe", {"topics": ["automation"]})
        snapshot = (await receive(socket, "event", "automation"))["data"]
        assert not snapshot["activities"] and not snapshot["runs"]
        answer = await request(socket, 2, "run_activity", {"id": "nope"})
        assert answer["ok"] is False and answer["error"]["code"] == "not_found"
        answer = await request(socket, 3, "run_activity", {"id": "x", "action": "explode"})
        assert answer["error"]["code"] == "bad_request"


async def test_activities_rest(hub: Any) -> None:
    body = await (await hub.get("/api/v1/activities")).json()
    assert body == {"activities": [], "problems": [], "runs": []}
    assert (await hub.post("/api/v1/activities/nope/start")).status == 404
    assert (await hub.post("/api/v1/activities/nope/explode")).status in (404, 405)


async def test_remote_activity_runs_against_home_assistant(
    aiohttp_server: Any, aiohttp_client: Any, fake_jellyfin: Any, fake_ha: Any, tmp_path: Path
) -> None:
    # pylint: disable=import-outside-toplevel,too-many-locals
    from tests.conftest import hub_settings
    from tests.test_activity import FakeRemote
    from uc_media_hub.api import create_app

    text = EXAMPLE.read_text().replace("remote_activity: Watch CoreElec", "remote_activity: Watch a movie")
    (tmp_path / "activities.yaml").write_text(text)
    fake_ha.states = [{"entity_id": entity} | state for entity, state in theater().items()]
    fake_remote = FakeRemote()
    jellyfin = await aiohttp_server(fake_jellyfin.app())
    home_assistant = await aiohttp_server(fake_ha.app())
    remote = await aiohttp_server(fake_remote.app())
    settings = hub_settings(
        jellyfin, tmp_path, home_assistant, remote_host=f"{remote.host}:{remote.port}", remote_pin="1234"
    )
    client = await aiohttp_client(create_app(settings))
    await asyncio.wait_for(fake_ha.subscribed.wait(), 3)
    await asyncio.wait_for(fake_remote.connected.wait(), 3)
    async with client.ws_connect("/api/v1/ws") as socket:
        await request(socket, 1, "subscribe", {"topics": ["automation"]})
        assert {"kind": "req", "id": 1, "msg": "subscribe_events", "msg_data": {"channels": ["entity_activity"]}} in (
            fake_remote.received
        )
        data = (await receive(socket, "event", "automation"))["data"]
        while "run" in data or not data["activities"] or "on_remote" not in data["activities"][0]:
            data = (await receive(socket, "event", "automation"))["data"]
        assert {a["id"]: a["on_remote"] for a in data["activities"]} == {
            "coreelec": True,
            "playstation": False,
            "apple_tv": False,
        }, "the page shows which Remote activities exist"

        await fake_remote.change("uc.main.movie", "ON")
        run = (await receive(socket, "event", "automation"))["data"]
        while "run" not in run:
            run = (await receive(socket, "event", "automation"))["data"]
        run = run["run"]
        assert run["activity"] == "coreelec" and run["trigger"] == "Remote: Watch a movie"
        assert steps(run)["turn on projector"][0] == "would do", "planned from Home Assistant's states"


async def test_full_activity_updates_also_trigger(
    aiohttp_server: Any, aiohttp_client: Any, fake_jellyfin: Any, fake_ha: Any, tmp_path: Path
) -> None:
    """The Remote sometimes sends an activity whole rather than just its new state."""
    # pylint: disable=import-outside-toplevel,too-many-locals
    from tests.conftest import hub_settings
    from tests.test_activity import FakeRemote
    from uc_media_hub.api import create_app

    text = EXAMPLE.read_text().replace("remote_activity: Play Playstation", "remote_activity: Play games")
    (tmp_path / "activities.yaml").write_text(text)
    fake_ha.states = [{"entity_id": entity} | state for entity, state in theater("on", "on", "CoreElec").items()]
    fake_remote = FakeRemote()
    jellyfin = await aiohttp_server(fake_jellyfin.app())
    home_assistant = await aiohttp_server(fake_ha.app())
    remote = await aiohttp_server(fake_remote.app())
    settings = hub_settings(
        jellyfin, tmp_path, home_assistant, remote_host=f"{remote.host}:{remote.port}", remote_pin="1234"
    )
    client = await aiohttp_client(create_app(settings))
    await asyncio.wait_for(fake_ha.subscribed.wait(), 3)
    await asyncio.wait_for(fake_remote.connected.wait(), 3)
    async with client.ws_connect("/api/v1/ws") as socket:
        await request(socket, 1, "subscribe", {"topics": ["automation", "activity"]})
        data = (await receive(socket, "event", "activity"))["data"]
        while not data["remote"]["connected"]:
            data = (await receive(socket, "event", "activity"))["data"]
        await fake_remote.change_whole("uc.main.games", "OFF")
        await fake_remote.change_whole("uc.main.games", "ON")
        data = (await receive(socket, "event", "automation"))["data"]
        while "run" not in data:
            data = (await receive(socket, "event", "automation"))["data"]
        assert (data["run"]["activity"], data["run"]["action"]) == ("playstation", "start")


async def test_a_run_reports_on_once(
    aiohttp_server: Any, aiohttp_client: Any, fake_jellyfin: Any, fake_ha: Any, tmp_path: Path
) -> None:
    """The Remote sends ON, RUNNING for each step, then ON again: that's one start."""
    # pylint: disable=import-outside-toplevel,too-many-locals
    from tests.conftest import hub_settings
    from tests.test_activity import FakeRemote
    from uc_media_hub.api import create_app

    text = EXAMPLE.read_text().replace("remote_activity: Watch CoreElec", "remote_activity: Watch a movie")
    (tmp_path / "activities.yaml").write_text(text)
    fake_ha.states = [{"entity_id": entity} | state for entity, state in theater().items()]
    fake_remote = FakeRemote()
    jellyfin = await aiohttp_server(fake_jellyfin.app())
    home_assistant = await aiohttp_server(fake_ha.app())
    remote = await aiohttp_server(fake_remote.app())
    settings = hub_settings(
        jellyfin, tmp_path, home_assistant, remote_host=f"{remote.host}:{remote.port}", remote_pin="1234"
    )
    client = await aiohttp_client(create_app(settings))
    async with client.ws_connect("/api/v1/ws") as socket:
        await request(socket, 1, "subscribe", {"topics": ["automation", "activity"]})
        data = (await receive(socket, "event", "activity"))["data"]
        while not data["remote"]["connected"]:
            data = (await receive(socket, "event", "activity"))["data"]
        for state in ("ON", "RUNNING", "RUNNING", "ON"):
            await fake_remote.change("uc.main.movie", state)
        await fake_remote.change_whole("uc.main.movie", "ON")
        await asyncio.sleep(0.3)
    runs = (await (await client.get("/api/v1/activities")).json())["runs"]
    assert [(r["activity"], r["action"]) for r in runs] == [("coreelec", "start")]
