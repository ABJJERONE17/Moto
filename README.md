# Paddock: F1 & MotoGP dashboard (Python)

A dark, bento-style motorsport dashboard. FastAPI serves both the JSON API and
the server-rendered pages (Jinja2 + plain CSS/JS, no Node build step). SQLite
is the only store; the browser never talks to upstream data sources.

## Run

```powershell
python -m venv .venv
.venv\Scripts\pip install -r backend\requirements.txt
cd backend
..\.venv\Scripts\python -m uvicorn app.main:app --reload
```

Open http://127.0.0.1:8000.

### Real F1 data (Phase 2)

```powershell
cd backend
..\.venv\Scripts\python -m scripts.fetch_f1              # calendar + latest finished weekend + standings
..\.venv\Scripts\python -m scripts.fetch_f1 --latest 3   # or --rounds 17,22, or --all (whole season, ~20 min)
```

Sources: fastf1 (calendar) + its Jolpica/Ergast client (circuits, grid, official standings),
OpenF1 (drivers, team colours, results, laps, tyre stints, pits, weather), Open-Meteo
(forecast for the next weekend). No keys or F1 account needed. Every fetch is logged in
`source_fetches`; finished sessions are fetched once, so re-running is cheap. Run it after
each session (or schedule it) to keep the site current. The first real run replaces the
F1 demo data.

### Real MotoGP / Moto2 / Moto3 data (Phase 3)

```powershell
cd backend
..\.venv\Scripts\python -m scripts.fetch_motogp                 # latest season: every finished round not cached yet
..\.venv\Scripts\python -m scripts.fetch_motogp --rounds 21,22  # or --year 2025, --classes MotoGP, --force
```

Source: MotoGP's public Pulselive JSON (no key). It loads the calendar for the results
season and the next one, then practice, combined qualifying (Q2, then the Q1 riders who did
not progress), sprint, warm-up and race classifications for all three classes, with session
weather, the fastest lap and the circuit lap record. Standings are rebuilt per round from
race + sprint results, then checked against the official table. Sessions the feed marks
cancelled (e.g. Phillip Island 2026) are stored as cancelled. The first full season takes
about 5 minutes (~470 requests); after that only new weekends are fetched.

Pulselive publishes no lap-by-lap timing as JSON, so the MotoGP pace card shows the
finishing gaps instead. When next season's timetable isn't published yet, its sessions use
the standard weekend schedule in circuit-local time and the countdown shows a
**Provisional times** badge. In the off-season the dashboard keeps showing the finished
championship while the countdown runs to next year's opener.

On first start (or when the demo calendar has run
out) the app seeds a **simulated** season so every widget has data. To reseed:
`python -m scripts.seed_demo` (from `backend/`).

## API (Phase 4)

Read-only JSON over the local database; interactive docs at http://127.0.0.1:8000/docs.
`year` defaults to the season the dashboard shows, `category` to the series' first class
(`F1`, or `MotoGP` / `Moto2` / `Moto3`).

| Endpoint | Returns |
|---|---|
| `GET /api/{series}/dashboard?category=` | everything the home page uses |
| `GET /api/{series}/seasons` | seasons held, which one is the default |
| `GET /api/{series}/competitors?year=&category=` | drivers/riders with team, number, championship position |
| `GET /api/{series}/events?year=&category=` | calendar with winner, sprint winner, pole, status |
| `GET /api/{series}/events/{id}?category=` | one weekend: circuit, every session with weather and full classification |
| `GET /api/{series}/sessions/{id}/laps?competitors=1,2` | lap times, sectors, tyres and stints (F1 only) |
| `GET /api/{series}/standings?year=&category=&kind=drivers\|teams` | table plus points scored and position after every round |
| `GET /api/{series}/h2h?a=&b=&year=&category=` | two competitors compared: season totals, race/qualifying/sprint duels, round by round, points progression |

`a` and `b` accept an id, a slug (`marc-marquez`) or a code (`ANT`, `MB72`); without `b`
the team-mate is used. Head-to-head duels only count rounds where both started.

## Pages (Phase 5)

| Page | What's on it |
|---|---|
| `/{series}` | Home: countdown, championship, circuit & weather, last race, standings |
| `/{series}/calendar?year=` | Every round with winner and pole; next round highlighted; links into each weekend |
| `/{series}/race/{id}` | Race Weekend Hub: session tabs (practice, qualifying with Q1/Q2/Q3, sprint, race) with weather and full classification; circuit facts and lap record; for F1 races, tyre strategy and a lap-time chart for up to 6 drivers |
| `/{series}/standings?kind=drivers\|teams` | Points progression (pick up to 8) and the full table with points scored in every round |
| `/{series}/h2h?a=&b=` | Any two drivers/riders: season summary, points race, round-by-round duels (defaults to the leader vs their team-mate) |

Add `?cls=Moto2` (or `Moto3`) to any MotoGP page for the other classes. All pages share
`templates/base.html`; `static/core.js` holds the shared helpers and line chart.

## Deploy (GitHub + Vercel)

How it fits together:

- **Vercel** serves the site from `index.py` (the FastAPI app, via Vercel's built-in FastAPI support) and reads
  `backend/data/deploy.db`, a read-only snapshot committed to the repo. Vercel's file system
  is read-only, so the site never writes; it installs only the root `requirements.txt`
  (FastAPI, Jinja2, SQLAlchemy). No environment variables are needed for the site to work.
- **GitHub Actions** (`.github/workflows/update-data.yml`) runs the F1 and MotoGP fetch
  scripts every Monday and Thursday (and on demand from the Actions tab), exports a new
  snapshot and commits it. Each commit makes Vercel redeploy, so the site stays current.

### Track map, live car positions and live timing

The **Race** tab draws the next circuit. For F1 it also shows every car as a dot in its
team colour, labelled with the first three letters of the surname, updating every 3 seconds during a session.

Beside it, the F1 **Live timing** card (every session: practice, qualifying, sprint, race) shows the running order
with places gained/lost, interval or gap to the leader, last and best laps (purple = fastest, green = personal best),
sector bars, current tyre and age, pit stops and an in-pit marker, plus the track status (yellow, SC, VSC, red,
chequered), the lap counter, live weather and race-control messages. Between sessions it shows the final timing
of the latest session for 7 days.

- **Race tab** (`/f1/live`, `/motogp/live`): the circuit coloured by timing sector (S1/S2/S3) with the start/finish
  line. While a session is live it shows a LIVE badge (top right), the cars on the map and the full timing tower
  with tyre history, fastest lap and pit stops. Under the map, a **gap to leader** strip places every driver's dot
  and code by seconds behind P1 (lapped cars grouped at the end). Otherwise it shows the map and "Session Not Started Yet" with
  the next session. MotoGP shows its circuit image and, during a session, a live timing tower (see below).
- F1 outlines live in `backend/app/static/tracks/{circuit}.json`, made by `python -m scripts.fetch_tracks`
  (MultiViewer's public circuit data, or a traced lap of OpenF1 positions for new circuits); sector
  boundaries come from one recorded lap's sector times.
- Car positions come from `GET /api/f1/live`, which relays OpenF1. **OpenF1 only serves data during a session to
  paying accounts.** To get live dots, add these in Vercel (Project → Settings → Environment Variables), then redeploy:

  | Name | Value |
  |---|---|
  | `OPENF1_USERNAME` | your OpenF1 account email |
  | `OPENF1_PASSWORD` | your OpenF1 account password |

  Without them the map shows the track and a note while a session runs.
- Replay a past session to see the dots: `/f1?replay=<OpenF1 session_key>&at=<UTC time>&track=<circuit>`,
  e.g. `/f1?replay=11428&at=2026-11-29T16:30:00Z&track=losail` (Qatar race).
- **MotoGP live timing is free.** `GET /api/motogp/live` relays MotoGP's public live-timing feed (Pulselive
  `timing-gateway/livetiming-lite`, no key). During any MotoGP / Moto2 / Moto3 session the Race tab shows the
  running order, interval/leader gaps, best and last laps, laps done and pit status, refreshed every 5 s.
  The feed is unofficial and may change or go offline. It has no rider positions, so the map stays the official
  circuit image. Add `?timing=1` to `/motogp/live` to show the latest session from the feed at any time.

After fetching data locally, refresh the snapshot before you commit:

```powershell
cd backend
..\.venv\Scripts\python -m scripts.export_db     # data/paddock.db -> data/deploy.db
```

To try the deployed mode locally: `$env:PADDOCK_READONLY=1` then start uvicorn as usual.

## Layout

```
backend/
  app/
    models.py      unified schema (Series, Circuit, Season, Team, Competitor,
                   SeasonEntry, Event, Session, Result, Lap, Stint, Standing, SourceFetch)
    db.py          engine, SQLite pragmas, session factory
    queries.py     one query per bento widget + dashboard() aggregate
    main.py        FastAPI app: /{series} page, /api/{series}/dashboard
    api.py         Phase 4 JSON endpoints (events, sessions, standings, h2h)
    live.py        /api/f1/live (OpenF1) and /api/motogp/live (MotoGP live-timing feed)
    templates/     base.html + dashboard, calendar, race, standings, h2h
    static/        app.css/pages.css, core.js (shared), app.js, race.js, standings.js, h2h.js
  scripts/
    common.py      throttled HTTP client, fetch log, forecast, standings helpers
    fetch_f1.py    real F1 ingestion
    fetch_motogp.py real MotoGP / Moto2 / Moto3 ingestion
    seed_demo.py   lap-by-lap race simulator -> demo season (only for series without real data)
    export_db.py   paddock.db -> deploy.db snapshot for the live site
  data/            paddock.db (working copy, git-ignored), deploy.db (committed snapshot)
index.py           Vercel entry point (Vercel routes every request to it)
.github/workflows/ scheduled data refresh
```

## Roadmap

1. Schema + demo dashboard (done)
2. `scripts/fetch_f1.py`: fastf1 / OpenF1 / Jolpica -> SQLite (done)
3. `scripts/fetch_motogp.py`: MotoGP Pulselive feed -> same schema (done; demo data remains the fallback until it is run)
4. API: events, event detail, session laps, standings, head-to-head (done)
5. Pages: Calendar, Race Weekend Hub, Standings, Head-to-Head (done)
