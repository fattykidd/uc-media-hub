# uc-media-hub

The media side of a custom [Unfolded Circle](https://www.unfoldedcircle.com/) Remote UI.

uc-media-hub runs in Docker on your server. It reads your Jellyfin libraries, Continue Watching and artwork, and serves them to the Remote in one small, stable shape, with every picture already sized for the Remote's screen. The Remote never has to talk to Jellyfin or shrink a poster itself.

> **Early days.** This first release covers Jellyfin libraries and artwork, with a test page to browse them. The Remote UI that uses it, state tracking across activities and automations come later.

## What it does

- Signs in to Jellyfin with an API key, as the user you choose (their libraries, watched status and Continue Watching).
- Lists your libraries, each library's poster wall (paged, with sorting), Recently Added and Continue Watching.
- Gives the details an info screen needs: overview, tagline, genres, running time, ratings, video and audio track, and how many versions a movie has.
- Lists what's inside shows, seasons and collections.
- Serves posters, backdrops and stills at the Remote's sizes. Jellyfin crops and scales each one once; the hub keeps it on disk, so the next request never reaches Jellyfin.

## Requirements

- Docker with Docker Compose.
- A Jellyfin server, version 10.9 or newer.
- A Jellyfin API key: in Jellyfin, **Dashboard → API Keys → +**, and give it a name such as `uc-media-hub`.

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
   | `HUB_PORT` | The port the hub listens on; `9200` unless that's taken |
   | `LOG_LEVEL` | `INFO`, or `DEBUG` when chasing a problem |

   `.env` holds your API key, so it is never committed to git.

3. Start it:

   ```
   docker compose up -d --build
   ```

4. Open `http://<server>:9200` in a browser. The test page shows whether the hub reached Jellyfin, then your libraries, Continue Watching, Recently Added and each library's posters. Click a poster for its details.

Artwork is cached in the `data` folder next to `docker-compose.yml`. It's safe to delete; it fills again as pictures are asked for.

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
| [aiohttp](https://github.com/aio-libs/aiohttp) | The hub's web server and its connection to Jellyfin | Apache-2.0 |
| [uv](https://github.com/astral-sh/uv) | Packaging and the Docker build | MIT / Apache-2.0 |

Inspired by [r3cui](https://github.com/jackhric/r3cui) by jackhric, a custom UI for the Unfolded Circle Remote.

Built with help from Claude (Anthropic).

## Licence

MIT, see [LICENSE](LICENSE).
