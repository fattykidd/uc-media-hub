# uc-media-hub

The media side of a custom [Unfolded Circle](https://www.unfoldedcircle.com/) Remote UI.

uc-media-hub runs in Docker on your server. It reads your Jellyfin libraries, Continue Watching and artwork, and serves them to the Remote in one small, stable shape, with every picture already sized for the Remote's screen. The Remote never has to talk to Jellyfin or shrink a poster itself.

> **Early days.** So far: Jellyfin libraries and artwork, and a live connection that tells the Remote what's playing on every player, which activity is running, and the moment something is watched or added. A test page shows it all, and activities can be described in a file and tried out as dry runs, which show what the hub would do without touching any device. The Remote UI that uses it, and activities that really run, come later.

## What it does

- Signs in to Jellyfin with an API key, as the user you choose (their libraries, watched status and Continue Watching).
- Lists your libraries, each library's poster wall (paged, with sorting), Recently Added and Continue Watching.
- Gives the details an info screen needs: overview, tagline, genres, running time, ratings, video and audio track, and how many versions a movie has.
- Lists what's inside shows, seasons and collections.
- Serves posters, backdrops and stills at the Remote's sizes. Jellyfin crops and scales each one once; the hub keeps it on disk, so the next request never reaches Jellyfin.
- Keeps a live connection open for the Remote and passes on changes as they happen:
  - **Now playing** on every player, in one list. Anything playing from Jellyfin (JellyELEC included) comes from Jellyfin itself, with the exact item's poster and details; other players (Batocera, a WiiM, an Apple TV...) come from Home Assistant.
  - **The running activity**, from the Remote.
  - **Library changes:** something watched, resumed, added or removed in Jellyfin.
  - **The hub's connections:** whether Jellyfin, Home Assistant and the Remote are reachable.
- Plans your theater's activities from a file you write: which devices to turn on, which input to pick, which lights to set, and how to shut it all down. For now each plan is a **dry run**: the hub works out every step from your devices' current states and shows it, without doing any of it. See [Activities](#activities).

## Requirements

- Docker with Docker Compose.
- A Jellyfin server, version 10.9 or newer.
- A Jellyfin API key: in Jellyfin, **Dashboard → API Keys → +**, and give it a name such as `uc-media-hub`.
- **Quick Connect** turned on in Jellyfin (**Dashboard → General**; on by default), for the live updates. See [Live updates](#live-updates).

## Installation

1. Get the code onto the machine that will run it:

   ```
   git clone https://github.com/fattykidd/uc-media-hub.git
   cd uc-media-hub
   ```

2. Copy `.env.example` to `.env` and fill it in:

   | Setting | What to put |
   |---|---|
   | `JELLYFIN_URL` | Your Jellyfin server, as you open it in a browser, e.g. `http://192.168.1.10:8096` |
   | `JELLYFIN_API_KEY` | The API key you made |
   | `JELLYFIN_USER` | The Jellyfin user whose libraries and watched status to show |
   | `HA_URL`, `HA_TOKEN` | Optional. Home Assistant's address, e.g. `http://192.168.1.20:8123`, and a long-lived access token (your HA profile → **Security** → **Long-lived access tokens**). Adds players outside Jellyfin to now playing |
   | `HA_MEDIA_PLAYERS` | Optional. The Home Assistant media players to show, comma-separated, e.g. `media_player.batocera,media_player.wiim_pro`; empty shows them all |
   | `REMOTE_HOST`, `REMOTE_PIN` | Optional. The Remote's address and its web configurator PIN (on the Remote under **Settings → Profile**). The hub uses the PIN once to make its own API key, kept in `data/`, to follow activities |
   | `HUB_PORT` | The port the hub listens on; `9200` unless that's taken |
   | `LOG_LEVEL` | `INFO`, or `DEBUG` when chasing a problem |

   `.env` holds your API key, so it is never committed to git.

3. Start it:

   ```
   docker compose up -d --build
   ```

4. Open `http://<server>:9200` in a browser. The test page shows whether the hub reached Jellyfin, then your libraries, Continue Watching, Recently Added and each library's posters. Click a poster for its details. **Live: on** at the top right means live updates are working; open **Live messages** at the bottom to watch them arrive.

Artwork is cached in the `data` folder next to `docker-compose.yml`. It's safe to delete; it fills again as pictures are asked for. The same folder holds `jellyfin-session.json`, the hub's sign-in for live updates.

## Activities

An activity, such as *Watch CoreElec* or *Play Playstation*, is a **base** (the devices every activity in a room shares: here the projector and the Hyperion), a **source** (the player) and the **input** the Hyperion switches to. The hub works out what to do from what's already on:

- **From cold** (the projector is off): the start lights, then the base devices, wake the source, put other sources to sleep, select the input, then the movie lights.
- **Switching** (the projector is already on): only wake the new source, put the old one to sleep and select the input. The lights stay as they are.
- **Turning off:** the leaving lights, then every base device and every source in the base, then, after a wait, the room lights off.

A step that's already done is skipped: a device already on, an input already selected.

To set them up:

1. Copy `activities.example.yaml` to `data/activities.yaml`. The example describes a theater with a projector, a Hyperion, JellyELEC, a PS5 and an Apple TV; change the entity ids, inputs and lights to yours.
2. Open the hub's page. **Activities** lists them, with any mistakes in the file in red, each naming where it is (for example `activities.apple_tv.mode must be dry_run, live, off`). The hub reads the file again within 5 seconds of a change, and keeps using the last good version while there's a mistake.
3. Click **Start** or **Off** to see what the hub would do. Each step says **would do**, **skipped** (and why) or **problem**, such as an entity Home Assistant doesn't know or an input the Hyperion doesn't have.

Activities also follow the Remote: give each one the `remote_activity` name it has on the Remote, and when you start that activity on the Remote, the hub plans the same run. The name is matched regardless of case; a card that says **(not on the Remote)** has a name the Remote doesn't have. The hub's log notes every activity the Remote turns on or off, and says so when no activity in the file follows it. Turning one activity off and another on within 4 seconds, in either order, counts as a switch, not a shutdown.

Each activity has a `mode`: `dry_run` (the default), `live` or `off`. In this version every run is a dry run, `live` included: the hub notes that live runs come in the next version. `off` leaves the activity out of the Remote's triggers. The hub reads device states from Home Assistant, so it needs `HA_URL` and `HA_TOKEN`; to follow the Remote it also needs `REMOTE_HOST` and `REMOTE_PIN`.

## Live updates

Jellyfin only sends its live "watched" and "added" updates to a signed-in user, never to an API key. So the hub signs in as `JELLYFIN_USER` through Quick Connect, by itself: it starts the request and, since API keys act as an administrator, approves it for that user in the same step. Nobody has to type a code, and no password is stored.

The same sign-in shows what each of your Jellyfin players is playing, which is how now playing knows the exact item JellyELEC is showing. The hub then shows up in Jellyfin under **Dashboard → Devices** as `uc-media-hub`. Deleting that device signs it out; it signs in again on its own within a minute. If Quick Connect is turned off, everything else keeps working, and the test page says live updates are off and why.

## API

Everything is JSON under `/api/v1`, except pictures. Errors come back as `{"error": "..."}`.

| Request | Returns |
|---|---|
| `GET /api/v1/health` | `{"ok": true}` when the hub is running (doesn't ask Jellyfin) |
| `GET /api/v1/status` | The hub's version, and whether Jellyfin answers and accepts the sign-in |
| `GET /api/v1/libraries` | The user's libraries |
| `GET /api/v1/libraries/<id>/items?start=0&limit=50&sort=name` | One page of a library's poster wall, plus the total. `sort` is `name`, `added`, `year`, `played` or `score`; `limit` is at most 200 |
| `GET /api/v1/libraries/<id>/latest?limit=20` | Recently Added, with new episodes grouped under their show |
| `GET /api/v1/continue?limit=20` | Continue Watching |
| `GET /api/v1/items/<id>` | Everything the info screen shows about one item |
| `GET /api/v1/items/<id>/children?start=0&limit=100` | A show's seasons, a season's episodes or a collection's movies |
| `GET /art/<id>/<size>.jpg?tag=<tag>` | A picture. Sizes: `poster` (240×360), `poster-large` (480×720), `backdrop` (960×540), `still` (480×270). Items carry ready-made links to these |
| `GET /api/v1/ws` | The live connection (WebSocket), below |
| `GET /api/v1/activities` | The activities in `data/activities.yaml`, any mistakes in it, and the latest runs |
| `POST /api/v1/activities/<id>/start` or `/off` | Plan a run of an activity, and return it |

An item looks like this:

```json
{
  "id": "…",
  "name": "Woe's Hollow",
  "kind": "episode",
  "year": 2025,
  "runtime": 52,
  "rating": "TV-MA",
  "score": 8.9,
  "played": false,
  "progress": 10,
  "unplayed": null,
  "subtitle": "Severance · S2 E4",
  "series_id": "…",
  "poster": "/art/<show>/poster.jpg?tag=…",
  "backdrop": "/art/<show>/backdrop.jpg?tag=…",
  "still": "/art/<episode>/still.jpg?tag=…"
}
```

`kind` is one of `movie`, `series`, `season`, `episode`, `collection`, `album`, `track`, `video`, `channel`, `folder` or `other`. `progress` is the percent watched while part-way through; `unplayed` counts the episodes left in a show or season. A picture's link changes when its artwork changes, so a cached copy can be kept for good.

### The live connection

Every message on `/api/v1/ws` is one JSON object with a `kind`: the client sends `req`, the hub answers each with a `resp` carrying the same `id`, and pushes changes as `event`s numbered by `seq` (from 1 on each connection). The hub greets every connection with a `hello` event listing its topics and requests.

```json
→ {"kind": "req", "id": 1, "msg": "subscribe", "data": {"topics": ["hub", "library"]}}
← {"kind": "resp", "id": 1, "ok": true, "data": {"topics": ["hub", "library"]}}
← {"kind": "event", "topic": "hub", "seq": 2, "data": {"snapshot": true, "version": "0.4.3", "jellyfin": {"reachable": true, "signed_in": true, "live": true, "error": null}}}
← {"kind": "event", "topic": "library", "seq": 3, "data": {"snapshot": true}}
← {"kind": "event", "topic": "library", "seq": 4, "data": {"changes": [{"reason": "played", "items": ["…"]}]}}
```

| Topic | Sent when | Data |
|---|---|---|
| `hub` | A connection goes up or down | `version`; `jellyfin`: `reachable`, `signed_in`, `live`, `error`; `home_assistant` and `remote`: `configured`, `connected`, `error` |
| `library` | Something is watched, resumed, added, changed or removed | `changes`: a list of `{reason, items}`; `reason` is `played`, `progress`, `updated`, `added` or `removed`, `items` the item ids |
| `now_playing` | A player starts, pauses, stops, changes title or seeks | `sources`: one per player playing or paused, below |
| `activity` | An activity starts or stops, or the Remote sleeps or wakes | `current`: the running activities; `activities`: all of them, each `{id, name, state}`; `remote`: `configured`, `connected`, `error` |
| `automation` | The activity file changes, or a run is planned | The snapshot, and each file change (`"file": true`), hold `activities` (each `{id, name, mode, remote_activity, source}`), `problems` and `runs`. A run sends `run`, below |

A now-playing source:

```json
{"source": "jellyfin:…", "name": "JellyELEC", "origin": "jellyfin", "state": "playing",
 "title": "Arrival", "subtitle": "2016", "item_id": "…", "kind": "movie",
 "poster": "/art/…/poster.jpg?tag=…", "art": "/art/…/backdrop.jpg?tag=…",
 "position": 1834, "duration": 6960, "updated_at": "2026-12-14T23:05:00Z"}
```

A run:

```json
{"activity": "playstation", "name": "Playstation", "action": "start", "mode": "dry_run",
 "trigger": "Remote: Play Playstation", "started_at": "2026-12-15T23:05:00Z", "state": "done",
 "steps": [{"step": "wake ps5", "result": "would do", "note": "rest_command.ps5_wakeup; waits up to 20 s for it, up to 3 tries"}]}
```

`trigger` is `UI`, `API` or `Remote: <activity>`. `state` is `done`, or `problems` when any step's `result` is `problem`; the others are `would do` and `skipped`.

`origin` is `jellyfin` or `home_assistant`; only Jellyfin's sources have an `item_id` and `poster`. `position` is in seconds at `updated_at`: plain progress doesn't send a message, so a client moves its progress bar on its own clock and only hears about pauses, seeks and changes. A player that both Jellyfin and Home Assistant report (JellyELEC as a Jellyfin session and a Kodi player) shows once, from Jellyfin. When the Remote sleeps, the last known activities stay in `activity` with `remote.connected` false.

Each subscription starts with a snapshot (`"snapshot": true`) holding the current state, so a client that reconnects after sleeping is up to date at once; nothing missed is replayed. Library changes are gathered for a second and sent together. The client refetches only the items it shows.

Requests: `subscribe` and `unsubscribe`, each with `{"topics": [...]}`, and `run_activity` with `{"id": "playstation", "action": "start"}` (`action` is `start` or `off`), which answers with the run. A refused request answers `"ok": false` with an `error` of `{code, message}`; codes are `bad_request`, `unknown_msg`, `unknown_topic` and `not_found`. The hub pings every 20 seconds and closes a connection that stops answering.

## Development

The project uses [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run pytest
uv run black --check src tests && uv run isort --check src tests && uv run flake8 src tests && uv run pylint src
```

To run it without Docker, put the settings in your environment (or `export $(cat .env | xargs)`), set `HUB_DATA` to a local folder, and run `uv run uc-media-hub`.

The tests run against a small fake Jellyfin server in `tests/conftest.py`, so they need no real server.

## Credits

| Project | Used for | Licence |
|---|---|---|
| [Jellyfin](https://jellyfin.org/) | The media server this reads from, and its API | GPL-2.0 (used over its API; none of its code is included) |
| [aiohttp](https://github.com/aio-libs/aiohttp) | The hub's web server, its live connection and its connections to Jellyfin | Apache-2.0 |
| [uv](https://github.com/astral-sh/uv) | Packaging and the Docker build | MIT / Apache-2.0 |

Inspired by [r3cui](https://github.com/jackhric/r3cui) by jackhric, a custom UI for the Unfolded Circle Remote.

Built with help from Claude (Anthropic).

## Licence

MIT, see [LICENSE](LICENSE).
