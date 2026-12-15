"""
The live connection (/api/v1/ws) and Jellyfin's live updates feeding it.

:license: MIT, see LICENSE for more details.
"""

# pytest passes fixtures in by the name they are defined under.
# pylint: disable=redefined-outer-name

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import MOVIE, SERIES, USER_ID, USER_TOKEN, FakeJellyfin
from uc_media_hub import live


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Batch and retry quickly, so the tests don't wait."""
    monkeypatch.setattr(live, "BATCH_SECONDS", 0.05)
    monkeypatch.setattr(live, "RETRY_SECONDS", (0.05,))


async def receive(socket: Any, kind: str | None = None, topic: str | None = None) -> dict[str, Any]:
    """Return the next message, skipping others until one of the wanted kind and topic arrives."""
    async with asyncio.timeout(3):
        while True:
            message = await socket.receive_json()
            if (kind is None or message["kind"] == kind) and (topic is None or message.get("topic") == topic):
                return message


async def request(socket: Any, request_id: int, msg: str, data: Any) -> dict[str, Any]:
    await socket.send_json({"kind": "req", "id": request_id, "msg": msg, "data": data})
    return await receive(socket, "resp")


async def test_hello_then_subscribe_with_snapshots(hub: Any, fake_jellyfin: FakeJellyfin) -> None:
    await asyncio.wait_for(fake_jellyfin.socket_open.wait(), 3)
    async with hub.ws_connect("/api/v1/ws") as socket:
        hello = await receive(socket)
        assert hello["kind"] == "event" and hello["topic"] == "hello" and hello["seq"] == 1
        assert hello["data"]["topics"] == ["hub", "library", "now_playing", "activity", "automation"]
        assert hello["data"]["msgs"] == ["subscribe", "unsubscribe", "run_activity"]

        await socket.send_json({"kind": "req", "id": 1, "msg": "subscribe", "data": {"topics": ["hub", "library"]}})
        answer, first, second = [await receive(socket) for _ in range(3)]
        assert answer == {"kind": "resp", "id": 1, "ok": True, "data": {"topics": ["hub", "library"]}}
        assert first["topic"] == "hub" and first["seq"] == 2
        assert first["data"]["snapshot"] is True
        assert first["data"]["jellyfin"]["live"] is True
        assert second == {"kind": "event", "topic": "library", "seq": 3, "data": {"snapshot": True}}

        again = await request(socket, 2, "subscribe", {"topics": ["hub"]})
        assert again["ok"] is True, "subscribing twice is fine"
        gone = await request(socket, 3, "unsubscribe", {"topics": ["library"]})
        assert gone["data"] == {"topics": ["hub"]}


@pytest.mark.parametrize(
    ("sent", "code", "request_id"),
    [
        ("not json", "bad_request", None),
        ({"kind": "event", "id": 1}, "bad_request", None),
        ({"kind": "req", "id": "seven", "msg": "subscribe"}, "bad_request", None),
        ({"kind": "req", "id": 4, "msg": "subscribe", "data": []}, "bad_request", 4),
        ({"kind": "req", "id": 5, "msg": "dance", "data": {}}, "unknown_msg", 5),
        ({"kind": "req", "id": 6, "msg": "subscribe", "data": {"topics": ["weather"]}}, "unknown_topic", 6),
        ({"kind": "req", "id": 7, "msg": "subscribe", "data": {"topics": "hub"}}, "bad_request", 7),
    ],
)
async def test_refused_requests(hub: Any, sent: Any, code: str, request_id: int | None) -> None:
    async with hub.ws_connect("/api/v1/ws") as socket:
        await receive(socket, "event", "hello")
        await socket.send_str(sent if isinstance(sent, str) else json.dumps(sent))
        answer = await receive(socket, "resp")
        assert answer["ok"] is False
        assert answer["error"]["code"] == code
        assert answer["id"] == request_id


@pytest.mark.usefixtures("hub")
async def test_quick_connect_sign_in_is_automatic(fake_jellyfin: FakeJellyfin, tmp_path: Path) -> None:
    await asyncio.wait_for(fake_jellyfin.socket_open.wait(), 3)
    assert fake_jellyfin.approved == [("123456", USER_ID)], "the hub approves its own code, for the configured user"
    assert f'Token="{USER_TOKEN}"' in fake_jellyfin.socket_headers[-1]
    saved = json.loads((tmp_path / "jellyfin-session.json").read_text())
    assert saved["token"] == USER_TOKEN and len(saved["device_id"]) == 32
    await asyncio.sleep(0.1)
    assert fake_jellyfin.keep_alives >= 1, "the hub says it's still there"


async def test_changes_arrive_batched(hub: Any, fake_jellyfin: FakeJellyfin) -> None:
    await asyncio.wait_for(fake_jellyfin.socket_open.wait(), 3)
    jellyfin = fake_jellyfin.sockets[-1]
    async with hub.ws_connect("/api/v1/ws") as socket:
        await request(socket, 1, "subscribe", {"topics": ["library"]})
        await receive(socket, "event", "library")  # the snapshot

        await jellyfin.send_json(
            {
                "MessageType": "UserDataChanged",
                "Data": {
                    "UserId": USER_ID,
                    "UserDataList": [
                        {"ItemId": MOVIE, "Played": True},
                        {"ItemId": "e" * 8 + "-" + "e" * 4 + "-" + "e" * 4 + "-" + "e" * 4 + "-" + "e" * 12},
                    ],
                },
            }
        )
        await jellyfin.send_json(
            {"MessageType": "LibraryChanged", "Data": {"ItemsAdded": [SERIES], "ItemsUpdated": [], "ItemsRemoved": []}}
        )
        event = await receive(socket, "event", "library")
        assert event["data"] == {
            "changes": [
                {"reason": "added", "items": [SERIES]},
                {"reason": "played", "items": [MOVIE]},
                {"reason": "updated", "items": [SERIES]},
            ]
        }, "one event for both messages, ids without dashes"


@pytest.mark.usefixtures("hub")
async def test_refused_token_signs_in_again(fake_jellyfin: FakeJellyfin) -> None:
    await asyncio.wait_for(fake_jellyfin.socket_open.wait(), 3)
    fake_jellyfin.socket_open.clear()
    fake_jellyfin.valid_tokens = set()
    await fake_jellyfin.sockets[-1].close()
    await asyncio.sleep(0.3)
    fake_jellyfin.valid_tokens = {USER_TOKEN}
    await asyncio.wait_for(fake_jellyfin.socket_open.wait(), 3)
    assert len(fake_jellyfin.approved) >= 2, "a refused token leads to a fresh Quick Connect"
    assert f'Token="{USER_TOKEN}"' in fake_jellyfin.socket_headers[-1]


async def test_quick_connect_off_is_reported(
    aiohttp_server: Any, aiohttp_client: Any, fake_jellyfin: FakeJellyfin, tmp_path: Path
) -> None:
    from uc_media_hub.api import create_app  # pylint: disable=import-outside-toplevel
    from uc_media_hub.config import Settings  # pylint: disable=import-outside-toplevel

    fake_jellyfin.quick_connect_enabled = False
    server = await aiohttp_server(fake_jellyfin.app())
    settings = Settings(str(server.make_url("")).rstrip("/"), "test-key", "fattykidd", data_dir=tmp_path)
    client = await aiohttp_client(create_app(settings))
    async with client.ws_connect("/api/v1/ws") as socket:
        await receive(socket, "event", "hello")
        await request(socket, 1, "subscribe", {"topics": ["hub"]})
        state = (await receive(socket, "event", "hub"))["data"]["jellyfin"]
        for _ in range(20):
            if state["error"]:
                break
            state = (await receive(socket, "event", "hub"))["data"]["jellyfin"]
        assert state["live"] is False
        assert state["reachable"] is True
        assert "Quick Connect is turned off" in state["error"]
    assert (await client.get("/api/v1/libraries")).status == 200, "browsing still works without live updates"
