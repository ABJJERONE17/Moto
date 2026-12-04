"""Widget summary queries — one function per Bento card, plus `dashboard()`."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import quote
import json
import math
from functools import lru_cache
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session as DB
from sqlalchemy.orm import selectinload

from .models import (
    Event,
    Lap,
    Result,
    Season,
    SeasonEntry,
    Series,
    Session,
    SessionStatus,
    SessionType,
    SourceFetch,
    Standing,
    StandingKind,
    Team,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def iso(dt: datetime | None) -> str | None:
    return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


def fmt_ms(ms: int | None, plus: bool = False) -> str | None:
    if ms is None:
        return None
    sign = "+" if plus else ""
    s = ms / 1000
    if s >= 3600:
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        return f"{sign}{int(h)}:{int(m):02d}:{sec:06.3f}"
    if s >= 60:
        m, sec = divmod(s, 60)
        return f"{sign}{int(m)}:{sec:06.3f}"
    return f"{sign}{s:.3f}"


# --------------------------------------------------------------------------- #
def get_series(db: DB, slug: str) -> Series | None:
    return db.scalar(select(Series).where(Series.slug == slug))


def current_season(db: DB, series: Series) -> Season | None:
    """Season the dashboard shows: the newest one with standings (so the off-season keeps showing the
    finished championship while the next calendar is already loaded), else the newest one."""
    has_table = select(Standing.id).where(Standing.season_id == Season.id).exists()
    return db.scalar(
        select(Season).where(Season.series_id == series.id)
        .order_by(has_table.desc(), Season.year.desc())
    )


def resolve_category(series: Series, category: str | None) -> str:
    cats = series.categories or [series.short_name]
    return category if category in cats else cats[0]


def _team_dict(t: Team | None) -> dict | None:
    if not t:
        return None
    return {"id": t.id, "slug": t.slug, "name": t.name, "short_name": t.short_name, "manufacturer": t.manufacturer,
            "color": t.primary_color, "color2": t.secondary_color, "ink": t.text_on_primary}


def entry_map(db: DB, season: Season, category: str) -> dict[int, SeasonEntry]:
    rows = db.scalars(
        select(SeasonEntry).where(SeasonEntry.season_id == season.id, SeasonEntry.category == category)
        .options(selectinload(SeasonEntry.competitor), selectinload(SeasonEntry.team))
    ).all()
    return {e.competitor_id: e for e in rows}


TRACKS_DIR = Path(__file__).resolve().parent / "static" / "tracks"


def map_url(c) -> str | None:
    """MotoGP's official circuit image (white on transparent), margin trimmed via wsrv.nl."""
    m = (c.meta or {}).get("map") if c else None
    return f"https://wsrv.nl/?url={quote(m, safe='')}&trim=10&w=300&output=png" if m else None


@lru_cache(maxsize=256)
def track_outline(slug: str) -> dict | None:
    """A small SVG path of an F1 circuit (same rotation as the live map), fitted in a 100-unit box."""
    f = TRACKS_DIR / f"{slug}.json"
    if not f.exists():
        return None
    t = json.loads(f.read_text(encoding="utf-8"))
    a = math.radians(t.get("rotation") or 0)
    cos, sin = math.cos(a), math.sin(a)
    pts = [(x * cos - y * sin, -(x * sin + y * cos)) for x, y in t["points"]]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    pad, size = 6, 100
    k = (size - 2 * pad) / max(max(xs) - min(xs), max(ys) - min(ys))
    step = max(1, len(pts) // 160)  # ~160 points is plenty at thumbnail size
    path = "M" + "L".join(f"{(x - min(xs)) * k + pad:.1f},{(y - min(ys)) * k + pad:.1f}" for x, y in pts[::step]) + "Z"
    return {"d": path, "w": round((max(xs) - min(xs)) * k + 2 * pad, 1), "h": round((max(ys) - min(ys)) * k + 2 * pad, 1)}


def photo_url(url: str | None, size: int = 160) -> str | None:
    """A small head-and-shoulders version of a headshot, sized for avatars.

    F1 headshots are already small squares. MotoGP's are full-body 1920x2884 PNGs (~3.6 MB), so they go
    through the free wsrv.nl image proxy: crop the top-centre square (the head), resize, convert to WebP.
    """
    if not url:
        return None
    if "photos.motogp.com" in url:
        return f"https://wsrv.nl/?url={quote(url, safe='')}&cx=460&cy=0&cw=1000&ch=1000&precrop&w={size}&h={size}&output=webp"
    return url


def _comp_dict(e: SeasonEntry) -> dict:
    c = e.competitor
    return {"id": c.id, "slug": c.slug, "first_name": c.first_name, "last_name": c.last_name, "code": c.code,
            "number": e.number, "country_code": c.country_code, "nationality": c.nationality,
            "photo": photo_url(c.headshot_url), "team": _team_dict(e.team)}


# --------------------------------------------------------------------------- #
# Widgets
# --------------------------------------------------------------------------- #
def next_up(db: DB, season: Season, category: str, now: datetime) -> dict | None:
    """Next (or live) session + its weekend schedule + circuit + weather. Looks across seasons, so
    after the finale the countdown runs to next year's opener once that calendar is loaded."""
    sess = db.scalar(
        select(Session).join(Event).join(Season)
        .where(Season.series_id == season.series_id, Season.year >= season.year, Session.category == category,
               Session.status != SessionStatus.CANCELLED,
               func.coalesce(Session.end_utc, Session.start_utc) > now)
        .order_by(Session.start_utc)
    )
    if not sess:
        return None
    ev = db.scalar(select(Event).where(Event.id == sess.event_id).options(selectinload(Event.circuit), selectinload(Event.sessions)))
    c = ev.circuit
    ev_season = db.get(Season, ev.season_id)
    race = next((s for s in ev.sessions if s.category == category and s.type == SessionType.RACE), None)
    return {
        "event": {"id": ev.id, "round": ev.round, "name": ev.name, "slug": ev.slug, "is_sprint_weekend": ev.is_sprint_weekend,
                  "start_date": ev.start_date.isoformat(), "end_date": ev.end_date.isoformat(),
                  "season_year": ev_season.year, "season_rounds": ev_season.total_rounds,
                  "next_season": ev_season.year != season.year},
        "provisional": any((s.meta or {}).get("provisional") for s in ev.sessions if s.category == category),
        "session": {"id": sess.id, "name": sess.name, "short_name": sess.short_name, "type": sess.type.value,
                    "start_utc": iso(sess.start_utc), "end_utc": iso(sess.end_utc),
                    "is_live": sess.start_utc <= now < (sess.end_utc or sess.start_utc)},
        "schedule": [
            {"id": s.id, "name": s.name, "short_name": s.short_name, "type": s.type.value, "start_utc": iso(s.start_utc),
             "end_utc": iso(s.end_utc), "status": ("CANCELLED" if s.status == SessionStatus.CANCELLED else "LIVE" if s.start_utc <= now < (s.end_utc or s.start_utc) else
                                                  "FINISHED" if (s.end_utc or s.start_utc) <= now else "SCHEDULED"),
             "is_next": s.id == sess.id}
            for s in ev.sessions if s.category == category
        ],
        "circuit": None if not c else {
            "slug": c.slug, "track_url": f"/static/tracks/{c.slug}.json" if (TRACKS_DIR / f"{c.slug}.json").exists() else None,
            "map_url": (map_url(c) or "").replace("&w=300", "&w=900") or None,
            "name": c.name, "locality": c.locality, "country": c.country, "country_code": c.country_code, "timezone": c.timezone,
            "length_km": c.length_km, "turns": c.turns, "first_held": c.first_held, "lap_record": fmt_ms(c.lap_record_ms),
            "lap_record_holder": c.lap_record_holder, "lap_record_year": c.lap_record_year, "race_laps": race.scheduled_laps if race else None,
            "race_distance_km": round(race.scheduled_laps * c.length_km, 1) if race and race.scheduled_laps and c.length_km else None,
        },
        "weather": {"summary": sess.weather_summary, "air_temp_c": sess.air_temp_c, "track_temp_c": sess.track_temp_c,
                    "humidity_pct": sess.humidity_pct, "wind_kph": sess.wind_kph, "rain_chance_pct": sess.rain_chance_pct,
                    "for_session": race.name if race else sess.name,
                    **({} if not race else {"air_temp_c": race.air_temp_c, "track_temp_c": race.track_temp_c,
                                            "humidity_pct": race.humidity_pct, "wind_kph": race.wind_kph,
                                            "rain_chance_pct": race.rain_chance_pct, "summary": race.weather_summary})},
    }


def standings(db: DB, season: Season, category: str, kind: StandingKind, entries: dict[int, SeasonEntry]) -> dict:
    """Latest table + points-per-round progression (for sparklines)."""
    rows = db.scalars(
        select(Standing).where(Standing.season_id == season.id, Standing.category == category, Standing.kind == kind)
        .order_by(Standing.round, Standing.position)
    ).all()
    if not rows:
        return {"round": 0, "rows": []}
    last_round = rows[-1].round
    key = (lambda s: s.competitor_id) if kind == StandingKind.COMPETITOR else (lambda s: s.team_id)
    prog: dict[int, list[float]] = defaultdict(list)
    for s in rows:
        prog[key(s)].append(s.points)
    teams = {e.team_id: e.team for e in entries.values()}
    latest = [s for s in rows if s.round == last_round]
    scorers = set(db.scalars(select(Standing.competitor_id).where(
        Standing.season_id == season.id, Standing.category == category,
        Standing.kind == StandingKind.COMPETITOR, Standing.round == last_round)))
    leader_pts = latest[0].points if latest else 0
    out = []
    for s in latest:
        item = {"position": s.position, "points": s.points, "gap": leader_pts - s.points, "wins": s.wins,
                "podiums": s.podiums, "poles": s.poles, "progression": prog[key(s)]}
        if kind == StandingKind.COMPETITOR:
            e = entries.get(s.competitor_id)
            if not e:
                continue
            item["competitor"] = _comp_dict(e)
        else:
            item["team"] = _team_dict(teams.get(s.team_id))
            item["drivers"] = [e.competitor.last_name for e in entries.values()
                               if e.team_id == s.team_id and e.competitor_id in scorers]
        out.append(item)
    return {"round": last_round, "rows": out}


def last_race(db: DB, season: Season, category: str, entries: dict[int, SeasonEntry]) -> dict | None:
    sess = db.scalar(
        select(Session).join(Event)
        .where(Event.season_id == season.id, Session.category == category, Session.type == SessionType.RACE,
               Session.status == SessionStatus.FINISHED)
        .order_by(Session.start_utc.desc())
    )
    if not sess:
        return None
    ev = db.get(Event, sess.event_id)
    results = db.scalars(select(Result).where(Result.session_id == sess.id).order_by(Result.sort_order)).all()
    fl = next((r for r in results if r.is_fastest_lap), None)

    def row(r: Result) -> dict:
        e = entries[r.competitor_id]
        return {"position": r.position, "competitor": _comp_dict(e), "grid": r.grid, "points": r.points,
                "time": fmt_ms(r.total_time_ms) if r.position == 1 else (
                    fmt_ms(r.gap_to_leader_ms, plus=True) if r.gap_to_leader_ms is not None else
                    (f"+{r.laps_behind} lap{'s' if r.laps_behind > 1 else ''}" if r.laps_behind else r.status.value)),
                "status": r.status.value, "best_lap": fmt_ms(r.best_lap_ms), "gap_ms": r.gap_to_leader_ms,
                "laps_behind": r.laps_behind}

    podium = [r for r in results if r.position and r.position <= 3]
    pace = lap_pace(db, sess.id, [r.competitor_id for r in podium], entries)
    return {
        "event": {"id": ev.id, "round": ev.round, "name": ev.name, "date": ev.end_date.isoformat()},
        "session": {"id": sess.id, "name": sess.name, "laps": sess.completed_laps},
        "podium": [row(r) for r in podium],
        "classification": [row(r) for r in results],
        "fastest_lap": None if not fl else {"competitor": _comp_dict(entries[fl.competitor_id]),
                                            "time": fmt_ms(fl.best_lap_ms), "lap": fl.best_lap_number},
        "pace": pace,
        "has_laps": any(s["laps"] for s in pace["series"]),
    }


def lap_pace(db: DB, session_id: int, competitor_ids: list[int], entries: dict[int, SeasonEntry]) -> dict:
    laps = db.execute(
        select(Lap.competitor_id, Lap.lap_number, Lap.lap_time_ms, Lap.position, Lap.compound, Lap.is_pit_in, Lap.is_pit_out)
        .where(Lap.session_id == session_id, Lap.competitor_id.in_(competitor_ids))
        .order_by(Lap.lap_number)
    ).all()
    series = {cid: {"competitor": _comp_dict(entries[cid]), "laps": []} for cid in competitor_ids}
    for cid, n, ms, pos, comp, pin, pout in laps:
        series[cid]["laps"].append({"lap": n, "ms": ms, "pos": pos, "compound": comp, "pit": bool(pin or pout)})
    return {"series": [series[c] for c in competitor_ids]}


def season_progress(db: DB, season: Season, category: str, now: datetime) -> dict:
    events = db.scalars(select(Event).where(Event.season_id == season.id).order_by(Event.round)
                        .options(selectinload(Event.circuit), selectinload(Event.sessions))).all()
    cal = []
    done = 0
    for ev in events:
        race = next((s for s in ev.sessions if s.category == category and s.type == SessionType.RACE), None)
        finished = bool(race and (race.end_utc or race.start_utc) <= now)
        done += finished
        cal.append({"round": ev.round, "name": ev.name, "country_code": ev.circuit.country_code if ev.circuit else None,
                    "date": ev.start_date.isoformat(), "race_utc": iso(race.start_utc) if race else None,
                    "status": "done" if finished else "upcoming", "sprint": ev.is_sprint_weekend})
    nxt = next((c for c in cal if c["status"] == "upcoming"), None)
    if nxt:
        nxt["status"] = "next"
    total = season.total_rounds or len(events)
    return {"year": season.year, "completed": done, "total": total, "pct": round(100 * done / total) if total else 0, "calendar": cal}


def teams_and_competitors(entries: dict[int, SeasonEntry]) -> dict:
    teams: dict[int, dict] = {}
    for e in entries.values():
        t = teams.setdefault(e.team_id, {**_team_dict(e.team), "competitors": []})
        t["competitors"].append(_comp_dict(e) | {"team": None})
    return {"teams": sorted(teams.values(), key=lambda t: t["name"])}


def last_updated(db: DB, series_slug: str) -> str | None:
    ts = db.scalar(select(func.max(SourceFetch.fetched_at)).where(SourceFetch.resource_key.like(f"{series_slug}:%"),
                                                                 SourceFetch.status == "ok"))
    return iso(ts)


def dashboard(db: DB, series_slug: str, category: str | None = None, now: datetime | None = None) -> dict | None:
    now = now or utcnow()
    series = get_series(db, series_slug)
    if not series:
        return None
    season = current_season(db, series)
    cat = resolve_category(series, category)
    entries = entry_map(db, season, cat)
    return {
        "generated_at": iso(now),
        "demo": bool((season.meta or {}).get("demo")),
        "source": (season.meta or {}).get("source", "demo"),
        "updated_at": last_updated(db, series.slug),
        "series": {"slug": series.slug, "name": series.name, "short_name": series.short_name, "categories": series.categories,
                   "category": cat, "competitor_label": series.competitor_label, "team_label": series.team_label,
                   "color": series.primary_color},
        "season": {"year": season.year},
        "next": next_up(db, season, cat, now),
        "drivers": standings(db, season, cat, StandingKind.COMPETITOR, entries),
        "teams": standings(db, season, cat, StandingKind.TEAM, entries),
        "last_race": last_race(db, season, cat, entries),
        "progress": season_progress(db, season, cat, now),
        "roster": teams_and_competitors(entries),
    }
