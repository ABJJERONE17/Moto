from __future__ import annotations

import json
from datetime import date
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session as DB

from . import api, live, queries
from .db import READ_ONLY, SessionLocal, get_db, init_db
from .models import Event, Season, Series, Session

APP_DIR = Path(__file__).resolve().parent


def _ensure_data() -> None:
    """Create tables; seed demo data for any series that has no data yet, and refresh
    demo series whose calendar has run out. Series holding real data are never touched."""
    init_db()
    from scripts.common import is_demo_series

    todo = []
    with SessionLocal() as db:
        for slug in ("f1", "motogp"):
            series = db.scalar(select(Series).where(Series.slug == slug))
            if series is None:
                todo.append(slug)
            elif is_demo_series(db, slug) and db.scalar(
                select(Session.id).join(Event).join(Season)
                .where(Season.series_id == series.id, Session.start_utc > queries.utcnow())
            ) is None:
                todo.append(slug)
    if todo:
        from scripts.seed_demo import seed

        seed(series=todo)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not READ_ONLY:  # the deployed snapshot is never modified
        _ensure_data()
    yield


app = FastAPI(title="Paddock — F1 & MotoGP", lifespan=lifespan)
app.include_router(live.router)  # before api.router, whose /api/{series}/... paths would shadow it
app.include_router(api.router)
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
templates = Jinja2Templates(directory=APP_DIR / "templates")


def _pts(x) -> str:
    """Points keep a half point (shortened races award half points): 302.5, else 302."""
    x = float(x or 0)
    return f"{x:.1f}" if x % 1 else f"{x:.0f}"


templates.env.filters["pts"] = _pts


# ------------------------------- API ---------------------------------------- #
@app.get("/api/{series}/dashboard")
def api_dashboard(series: str, category: str | None = None, db: DB = Depends(get_db)):
    data = queries.dashboard(db, series, category)
    if data is None:
        raise HTTPException(404, f"Unknown series '{series}'")
    return data


# ------------------------------- Pages -------------------------------------- #
def _json(data) -> str:
    return json.dumps(data, ensure_ascii=False, default=str).replace("</", "<\\/")


def _daterange(start: str, end: str) -> str:
    """'2026-11-27', '2026-11-29' -> '27–29 Nov' (or '30 Oct – 1 Nov')."""
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    if a.month == b.month:
        return f"{a.day}–{b.day} {b:%b}" if a != b else f"{a.day} {a:%b}"
    return f"{a.day} {a:%b} – {b.day} {b:%b}"


templates.env.filters["daterange"] = _daterange


def _page(request: Request, db: DB, series_slug: str, cls: str | None, page: str, template: str,
          cls_base: str, api_url: str | None = None, **ctx):
    """Render a page with the context every page shares (series switcher, class chips, footer)."""
    series = queries.get_series(db, series_slug)
    if not series:
        raise HTTPException(404, f"Unknown series '{series_slug}'")
    season = queries.current_season(db, series)
    cat = queries.resolve_category(series, cls)
    S = {"slug": series.slug, "name": series.name, "short_name": series.short_name, "categories": series.categories,
         "category": cat, "color": series.primary_color, "competitor_label": series.competitor_label,
         "team_label": series.team_label}
    base = {"S": S, "page": page, "cls_base": cls_base, "api_url": api_url,
            "demo": bool((season.meta or {}).get("demo")) if season else False,
            "source": (season.meta or {}).get("source", "demo") if season else "",
            "updated_at": queries.last_updated(db, series.slug)}
    return templates.TemplateResponse(request, template, base | ctx)


def _cat(db: DB, series: str, cls: str | None) -> str | None:
    s = queries.get_series(db, series)
    return queries.resolve_category(s, cls) if s else None


@app.get("/")
def home():
    return RedirectResponse("/f1")


@app.get("/{series}")
def dashboard_page(request: Request, series: str, cls: str | None = None, db: DB = Depends(get_db)):
    data = queries.dashboard(db, series, cls)
    if data is None:
        raise HTTPException(404, f"Unknown series '{series}'")
    return _page(request, db, series, cls, "home", "dashboard.html", f"/{series}",
                 f"/api/{series}/dashboard?category={data['series']['category']}",
                 d=data, data_json=_json(data))


@app.get("/{series}/live")
def race_live_page(request: Request, series: str, cls: str | None = None, db: DB = Depends(get_db)):
    """Race tab: sector map + live timing while a session runs, "Session Not Started Yet" otherwise."""
    data = queries.dashboard(db, series, cls)
    if data is None:
        raise HTTPException(404, f"Unknown series '{series}'")
    return _page(request, db, series, cls, "live", "live.html", f"/{series}/live",
                 "/api/f1/live" if series == "f1" else None, d=data, data_json=_json(data))


@app.get("/{series}/calendar")
def calendar_page(request: Request, series: str, cls: str | None = None, year: int | None = None,
                  db: DB = Depends(get_db)):
    cat = _cat(db, series, cls)
    data = api.events(series=series, year=year, category=cat, db=db)
    seasons = api.seasons(series=series, db=db)["seasons"]
    nxt = next((e for e in data["events"] if e["race_status"] == "SCHEDULED"), None)
    return _page(request, db, series, cls, "calendar", "calendar.html",
                 f"/{series}/calendar" + (f"?year={year}" if year else ""),
                 f"/api/{series}/events?year={data['season']}&category={cat}",
                 cal=data, seasons=seasons, next_id=nxt["id"] if nxt else None)


@app.get("/{series}/race/{event_id}")
def race_page(request: Request, series: str, event_id: int, cls: str | None = None, db: DB = Depends(get_db)):
    cat = _cat(db, series, cls)
    ev = api.event_detail(series=series, event_id=event_id, category=cat, db=db)
    race = next((x for x in ev["sessions"] if x["type"] == "RACE" and x["results"]), None)
    laps = api.session_laps(series=series, session_id=race["id"], competitors=None, db=db) \
        if race and race["has_laps"] else None
    # default tab: the most recent session with results, else the next one
    done = [x for x in ev["sessions"] if x["results"]]
    upcoming = [x for x in ev["sessions"] if x["status"] in ("SCHEDULED", "LIVE")]
    active = (done[-1] if done else (upcoming[0] if upcoming else (ev["sessions"][0] if ev["sessions"] else None)))
    chart = None
    if laps:
        chart = {"laps": [{"c": c["competitor"], "pos": c["position"], "laps": [[l["lap"], l["ms"], l["compound"],
                           int(l["pit_in"] or l["pit_out"])] for l in c["laps"]], "stints": c["stints"]}
                          for c in laps["competitors"]],
                 "race_laps": race["completed_laps"] or race["scheduled_laps"]}
    return _page(request, db, series, cls, "race", "race.html", f"/{series}/race/{event_id}",
                 f"/api/{series}/events/{event_id}?category={cat}",
                 ev=ev, active_id=active["id"] if active else None, page_json=_json(chart) if chart else None)


@app.get("/{series}/standings")
def standings_page(request: Request, series: str, cls: str | None = None, year: int | None = None,
                   kind: str = "drivers", db: DB = Depends(get_db)):
    cat = _cat(db, series, cls)
    kind = "teams" if kind in ("teams", "constructors") else "drivers"
    data = api.standings(series=series, year=year, category=cat, kind=kind, db=db)
    seasons = [s for s in api.seasons(series=series, db=db)["seasons"] if s["has_standings"]]
    max_scored = max((r["scored"] for row in data["rows"] for r in row["rounds"]), default=0)
    return _page(request, db, series, cls, "standings", "standings.html",
                 f"/{series}/standings?kind={kind}" + (f"&year={year}" if year else ""),
                 f"/api/{series}/standings?year={data['season']}&category={cat}&kind={kind}",
                 st=data, seasons=seasons, kind=kind, max_scored=max_scored, page_json=_json(data))


@app.get("/{series}/h2h")
def h2h_page(request: Request, series: str, cls: str | None = None, a: str | None = None, b: str | None = None,
             year: int | None = None, db: DB = Depends(get_db)):
    cat = _cat(db, series, cls)
    roster = api.competitors(series=series, year=year, category=cat, db=db)["competitors"]
    error = None
    data = None
    if roster:
        a = a or roster[0]["slug"]  # default: the championship leader vs their team-mate
        try:
            data = api.head_to_head(series=series, a=a, b=b or None, year=year, category=cat, db=db)
        except HTTPException as e:
            error = e.detail
    return _page(request, db, series, cls, "h2h", "h2h.html", f"/{series}/h2h",
                 f"/api/{series}/h2h?a={data['a']['slug']}&b={data['b']['slug']}&category={cat}" if data else None,
                 h=data, roster=roster, error=error, page_json=_json(data) if data else None)
