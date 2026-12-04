"""Phase 4 — read-only JSON API over the local SQLite store.

Every endpoint is scoped to a series (f1 / motogp) and optionally a season `year` and `category`
(F1 | MotoGP, Moto2, Moto3). Without `year` the dashboard's season is used: the newest one with
standings. Nothing here calls an upstream source.

    GET /api/{series}/seasons
    GET /api/{series}/competitors?year=&category=
    GET /api/{series}/events?year=&category=
    GET /api/{series}/events/{event_id}?category=
    GET /api/{series}/sessions/{session_id}/laps?competitors=1,2
    GET /api/{series}/standings?year=&category=&kind=drivers|teams
    GET /api/{series}/h2h?a=&b=&year=&category=          (a/b: competitor slug or id; b defaults to a's teammate)
"""

from __future__ import annotations

from collections import defaultdict
from statistics import mean

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session as DB
from sqlalchemy.orm import selectinload

from . import queries as q
from .db import get_db
from .models import (
    Competitor,
    Event,
    Lap,
    Result,
    ResultStatus,
    Season,
    SeasonEntry,
    Series,
    Session,
    SessionStatus,
    SessionType,
    Standing,
    StandingKind,
    Stint,
)

router = APIRouter(prefix="/api/{series}", tags=["paddock"])

RACE_LIKE = (SessionType.RACE, SessionType.SPRINT)
QUALI_LIKE = (SessionType.QUALIFYING, SessionType.SPRINT_QUALIFYING)


# --------------------------------------------------------------------------- #
# Resolution helpers
# --------------------------------------------------------------------------- #
def _series(db: DB, slug: str) -> Series:
    s = q.get_series(db, slug)
    if not s:
        raise HTTPException(404, f"Unknown series '{slug}'")
    return s


def _season(db: DB, series: Series, year: int | None) -> Season:
    if year is None:
        season = q.current_season(db, series)
    else:
        season = db.scalar(select(Season).where(Season.series_id == series.id, Season.year == year))
    if not season:
        raise HTTPException(404, f"No {series.short_name} season {year or ''}".strip())
    return season


def _category(series: Series, category: str | None) -> str:
    cats = series.categories or [series.short_name]
    if category is None:
        return cats[0]
    match = next((c for c in cats if c.lower() == category.lower()), None)
    if not match:
        raise HTTPException(400, f"Unknown category '{category}' for {series.short_name}; use one of {cats}")
    return match


def _ctx(db: DB, series_slug: str, year: int | None, category: str | None):
    series = _series(db, series_slug)
    return series, _season(db, series, year), _category(series, category)


def _numbers(db: DB, season: Season, category: str) -> dict[int, int | None]:
    return {cid: n for cid, n in db.execute(select(SeasonEntry.competitor_id, SeasonEntry.number)
                                            .where(SeasonEntry.season_id == season.id,
                                                   SeasonEntry.category == category))}


def _comp(c: Competitor, team, number: int | None = None) -> dict:
    return {"id": c.id, "slug": c.slug, "first_name": c.first_name, "last_name": c.last_name, "code": c.code,
            "number": number, "country_code": c.country_code, "nationality": c.nationality,
            "headshot_url": c.headshot_url, "team": q._team_dict(team)}


def _event_head(ev: Event) -> dict:
    c = ev.circuit
    return {"id": ev.id, "round": ev.round, "name": ev.name, "slug": ev.slug, "official_name": ev.official_name,
            "start_date": ev.start_date.isoformat(), "end_date": ev.end_date.isoformat(), "status": ev.status.value,
            "is_sprint_weekend": ev.is_sprint_weekend,
            "circuit": None if not c else {"name": c.name, "locality": c.locality, "country": c.country,
                                           "country_code": c.country_code, "slug": c.slug,
                                           "outline": q.track_outline(c.slug), "map_url": q.map_url(c)}}


def _result_time(r: Result, stype: SessionType) -> str | None:
    """What the classification column shows: winner's time, gap, laps down, best lap or status."""
    if stype in RACE_LIKE:
        if r.position == 1:
            return q.fmt_ms(r.total_time_ms)
        if r.position and r.gap_to_leader_ms is not None:
            return q.fmt_ms(r.gap_to_leader_ms, plus=True)
        if r.position and r.laps_behind:
            return f"+{r.laps_behind} lap{'s' if r.laps_behind > 1 else ''}"
        return r.status.value if r.status != ResultStatus.FINISHED else None
    return q.fmt_ms(r.best_lap_ms) if r.best_lap_ms else (r.status_detail or r.status.value if not r.position else None)


def _result_row(r: Result, stype: SessionType, numbers: dict[int, int | None]) -> dict:
    meta = r.meta or {}
    return {
        "position": r.position, "sort_order": r.sort_order, "status": r.status.value, "status_detail": r.status_detail,
        "competitor": _comp(r.competitor, r.team, numbers.get(r.competitor_id)),
        "grid": r.grid, "positions_gained": (r.grid - r.position) if (r.grid and r.position) else None,
        "laps": r.laps_completed, "time": _result_time(r, stype), "total_time_ms": r.total_time_ms,
        "gap_ms": r.gap_to_leader_ms, "laps_behind": r.laps_behind or 0,
        "best_lap": q.fmt_ms(r.best_lap_ms), "best_lap_ms": r.best_lap_ms, "best_lap_number": r.best_lap_number,
        "is_fastest_lap": r.is_fastest_lap, "top_speed_kph": r.top_speed_kph, "pit_stops": r.pit_stops,
        "points": r.points,
        **({"qualifying": parts} if stype in QUALI_LIKE and (parts := _quali_parts(meta)) else {}),
    }


def _quali_parts(meta: dict) -> dict[str, str]:
    """Q1/Q2/Q3 lap times, whichever way the ingester stored them (F1: q1_ms ints, MotoGP: '01:27.844')."""
    out = {}
    for k in ("q1", "q2", "q3"):
        v = meta.get(f"{k}_ms") or meta.get(k)
        if isinstance(v, str):
            mins, _, secs = v.rpartition(":")
            try:
                v = int(round((int(mins or 0) * 60 + float(secs)) * 1000))
            except ValueError:
                v = None
        if v:
            out[k] = q.fmt_ms(int(v))
    return out


def _find_competitor(db: DB, series: Series, key: str) -> Competitor:
    stmt = select(Competitor).where(Competitor.series_id == series.id)
    c = db.scalar(stmt.where(Competitor.id == int(key))) if key.isdigit() else None
    c = c or db.scalar(stmt.where(Competitor.slug == key.lower()))
    c = c or db.scalar(stmt.where(Competitor.code == key.upper()))
    if not c:
        raise HTTPException(404, f"No {series.competitor_label.lower()} '{key}' in {series.short_name}")
    return c


# --------------------------------------------------------------------------- #
# Seasons / competitors
# --------------------------------------------------------------------------- #
@router.get("/seasons")
def seasons(series: str, db: DB = Depends(get_db)):
    s = _series(db, series)
    shown = q.current_season(db, s)
    out = []
    for season in db.scalars(select(Season).where(Season.series_id == s.id).order_by(Season.year.desc())):
        has_table = db.scalar(select(Standing.id).where(Standing.season_id == season.id).limit(1)) is not None
        out.append({"year": season.year, "rounds": season.total_rounds, "has_standings": has_table,
                    "is_default": shown is not None and season.id == shown.id,
                    "demo": bool((season.meta or {}).get("demo")), "source": (season.meta or {}).get("source")})
    return {"series": {"slug": s.slug, "name": s.name, "categories": s.categories,
                       "competitor_label": s.competitor_label, "team_label": s.team_label}, "seasons": out}


@router.get("/competitors")
def competitors(series: str, year: int | None = None, category: str | None = None, db: DB = Depends(get_db)):
    s, season, cat = _ctx(db, series, year, category)
    entries = q.entry_map(db, season, cat)
    last_round = db.scalar(select(Standing.round).where(Standing.season_id == season.id, Standing.category == cat)
                           .order_by(Standing.round.desc()))
    pos = {cid: (p, pts) for cid, p, pts in db.execute(
        select(Standing.competitor_id, Standing.position, Standing.points).where(
            Standing.season_id == season.id, Standing.category == cat,
            Standing.kind == StandingKind.COMPETITOR, Standing.round == last_round))}
    rows = [q._comp_dict(e) | {"championship_position": pos.get(cid, (None, 0))[0],
                               "points": pos.get(cid, (None, 0))[1],
                               "headshot_url": e.competitor.headshot_url} for cid, e in entries.items()]
    rows.sort(key=lambda r: (r["championship_position"] or 999, r["last_name"]))
    return {"season": season.year, "category": cat, "competitors": rows}


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #
@router.get("/events")
def events(series: str, year: int | None = None, category: str | None = None, db: DB = Depends(get_db)):
    s, season, cat = _ctx(db, series, year, category)
    evs = db.scalars(select(Event).where(Event.season_id == season.id).order_by(Event.round)
                     .options(selectinload(Event.circuit), selectinload(Event.sessions))).all()
    # winners (race P1) and pole sitters (qualifying P1) for the whole season in one query
    top = db.execute(
        select(Session.event_id, Session.type, Result).join(Result, Result.session_id == Session.id)
        .join(Event).where(Event.season_id == season.id, Session.category == cat, Result.position == 1,
                           Session.type.in_([SessionType.RACE, SessionType.QUALIFYING, SessionType.SPRINT]))
        .options(selectinload(Result.competitor), selectinload(Result.team))
    ).all()
    numbers = _numbers(db, season, cat)
    p1 = {(eid, t): _comp(r.competitor, r.team, numbers.get(r.competitor_id)) for eid, t, r in top}
    now = q.utcnow()
    out = []
    for ev in evs:
        sess = [x for x in ev.sessions if x.category == cat]
        race = next((x for x in sess if x.type == SessionType.RACE), None)
        out.append(_event_head(ev) | {
            "race_utc": q.iso(race.start_utc) if race else None,
            "race_status": (race.status.value if race and race.status == SessionStatus.CANCELLED else
                            "FINISHED" if race and (race.end_utc or race.start_utc) <= now else "SCHEDULED"),
            "provisional_times": any((x.meta or {}).get("provisional") for x in sess),
            "winner": p1.get((ev.id, SessionType.RACE)), "sprint_winner": p1.get((ev.id, SessionType.SPRINT)),
            "pole": p1.get((ev.id, SessionType.QUALIFYING)),
            "has_results": (ev.id, SessionType.RACE) in p1 or (ev.id, SessionType.QUALIFYING) in p1,
        })
    return {"season": season.year, "category": cat, "events": out}


@router.get("/events/{event_id}")
def event_detail(series: str, event_id: int, category: str | None = None, db: DB = Depends(get_db)):
    s = _series(db, series)
    ev = db.scalar(select(Event).join(Season).where(Event.id == event_id, Season.series_id == s.id)
                   .options(selectinload(Event.circuit),
                            selectinload(Event.sessions).selectinload(Session.results).selectinload(Result.competitor),
                            selectinload(Event.sessions).selectinload(Session.results).selectinload(Result.team)))
    if not ev:
        raise HTTPException(404, f"No {s.short_name} event {event_id}")
    season = db.get(Season, ev.season_id)
    cat = _category(s, category)
    numbers = _numbers(db, season, cat)
    now = q.utcnow()
    sessions = []
    for x in sorted((x for x in ev.sessions if x.category == cat), key=lambda x: x.start_utc):
        results = sorted(x.results, key=lambda r: r.sort_order)
        live = x.start_utc <= now < (x.end_utc or x.start_utc)
        sessions.append({
            "id": x.id, "name": x.name, "short_name": x.short_name, "type": x.type.value,
            "start_utc": q.iso(x.start_utc), "end_utc": q.iso(x.end_utc),
            "status": "CANCELLED" if x.status == SessionStatus.CANCELLED else "LIVE" if live else
                      "FINISHED" if (x.end_utc or x.start_utc) <= now else "SCHEDULED",
            "provisional_time": bool((x.meta or {}).get("provisional")),
            "scheduled_laps": x.scheduled_laps, "completed_laps": x.completed_laps,
            "weather": {"summary": x.weather_summary, "air_temp_c": x.air_temp_c, "track_temp_c": x.track_temp_c,
                        "humidity_pct": x.humidity_pct, "wind_kph": x.wind_kph, "rain_chance_pct": x.rain_chance_pct,
                        "is_wet": x.is_wet, "source": (x.meta or {}).get("weather_source")},
            "has_laps": db.scalar(select(Lap.id).where(Lap.session_id == x.id).limit(1)) is not None,
            "results": [_result_row(r, x.type, numbers) for r in results],
        })
    c = ev.circuit
    siblings = db.execute(select(Event.id, Event.round).where(Event.season_id == season.id).order_by(Event.round)).all()
    idx = next(i for i, (eid, _) in enumerate(siblings) if eid == ev.id)
    return {
        "season": season.year, "category": cat, "categories": s.categories,
        "event": _event_head(ev),
        "circuit": None if not c else {
            "name": c.name, "locality": c.locality, "country": c.country, "country_code": c.country_code,
            "timezone": c.timezone, "latitude": c.latitude, "longitude": c.longitude, "length_km": c.length_km,
            "turns": c.turns, "left_turns": c.left_turns, "right_turns": c.right_turns,
            "longest_straight_m": c.longest_straight_m, "first_held": c.first_held,
            "lap_record": q.fmt_ms(c.lap_record_ms), "lap_record_holder": c.lap_record_holder,
            "lap_record_year": c.lap_record_year, "map_url": (c.meta or {}).get("map")},
        "sessions": sessions,
        "prev_event_id": siblings[idx - 1][0] if idx > 0 else None,
        "next_event_id": siblings[idx + 1][0] if idx + 1 < len(siblings) else None,
    }


@router.get("/sessions/{session_id}/laps")
def session_laps(series: str, session_id: int, competitors: str | None = Query(None, description="comma-separated ids"),
                 db: DB = Depends(get_db)):
    s = _series(db, series)
    sess = db.scalar(select(Session).join(Event).join(Season).where(Session.id == session_id, Season.series_id == s.id))
    if not sess:
        raise HTTPException(404, f"No {s.short_name} session {session_id}")
    ids = [int(x) for x in competitors.split(",") if x.strip().isdigit()] if competitors else None
    stmt = select(Lap).where(Lap.session_id == session_id).order_by(Lap.competitor_id, Lap.lap_number)
    st_stmt = select(Stint).where(Stint.session_id == session_id).order_by(Stint.competitor_id, Stint.stint_number)
    if ids:
        stmt, st_stmt = stmt.where(Lap.competitor_id.in_(ids)), st_stmt.where(Stint.competitor_id.in_(ids))
    laps, stints = defaultdict(list), defaultdict(list)
    for l in db.scalars(stmt):
        laps[l.competitor_id].append({"lap": l.lap_number, "ms": l.lap_time_ms, "position": l.position,
                                      "s1": l.sector1_ms, "s2": l.sector2_ms, "s3": l.sector3_ms, "s4": l.sector4_ms,
                                      "compound": l.compound, "tyre_age": l.tyre_age_laps, "pit_in": l.is_pit_in,
                                      "pit_out": l.is_pit_out, "deleted": l.is_deleted})
    for st in db.scalars(st_stmt):
        stints[st.competitor_id].append({"stint": st.stint_number, "compound": st.compound, "lap_start": st.lap_start,
                                         "lap_end": st.lap_end, "tyre_age_at_start": st.tyre_age_at_start})
    results = {r.competitor_id: r for r in db.scalars(select(Result).where(Result.session_id == session_id)
                                                     .options(selectinload(Result.competitor), selectinload(Result.team)))}
    who = ids or sorted(set(laps) | set(results), key=lambda c: results[c].sort_order if c in results else 999)
    return {"session": {"id": sess.id, "name": sess.name, "type": sess.type.value, "category": sess.category},
            "available": bool(laps),
            "competitors": [{"competitor": _comp(results[c].competitor, results[c].team) if c in results else {"id": c},
                             "position": results[c].position if c in results else None,
                             "laps": laps.get(c, []), "stints": stints.get(c, [])} for c in who]}


# --------------------------------------------------------------------------- #
# Standings
# --------------------------------------------------------------------------- #
@router.get("/standings")
def standings(series: str, year: int | None = None, category: str | None = None,
              kind: str = Query("drivers", pattern="^(drivers|riders|competitors|teams|constructors)$"),
              db: DB = Depends(get_db)):
    s, season, cat = _ctx(db, series, year, category)
    k = StandingKind.TEAM if kind in ("teams", "constructors") else StandingKind.COMPETITOR
    rows = db.scalars(select(Standing).where(Standing.season_id == season.id, Standing.category == cat,
                                             Standing.kind == k).order_by(Standing.round, Standing.position)).all()
    evs = {e.round: e for e in db.scalars(select(Event).where(Event.season_id == season.id)
                                          .options(selectinload(Event.circuit)))}
    rounds = sorted({r.round for r in rows})
    by_key: dict[int, dict[int, Standing]] = defaultdict(dict)
    key = (lambda r: r.competitor_id) if k == StandingKind.COMPETITOR else (lambda r: r.team_id)
    for r in rows:
        by_key[key(r)][r.round] = r
    entries = q.entry_map(db, season, cat)
    teams = {e.team_id: e.team for e in entries.values()}
    last = rounds[-1] if rounds else None
    latest = sorted((v[last] for v in by_key.values() if last in v), key=lambda r: r.position)
    leader = latest[0].points if latest else 0
    scorers = set(db.scalars(select(Standing.competitor_id).where(
        Standing.season_id == season.id, Standing.category == cat,
        Standing.kind == StandingKind.COMPETITOR, Standing.round == last))) if k == StandingKind.TEAM else set()
    out = []
    for i, st in enumerate(latest):
        hist = by_key[key(st)]
        per_round, prev = [], 0.0
        for rnd in rounds:
            h = hist.get(rnd)
            cum = h.points if h else prev
            per_round.append({"round": rnd, "scored": round(cum - prev, 1), "cumulative": cum,
                              "position": h.position if h else None})
            prev = cum
        item = {"position": st.position, "points": st.points, "gap_to_leader": round(leader - st.points, 1),
                "gap_to_next": round(latest[i - 1].points - st.points, 1) if i else None,
                "wins": st.wins, "podiums": st.podiums, "poles": st.poles, "rounds": per_round}
        if k == StandingKind.COMPETITOR:
            e = entries.get(st.competitor_id)
            if not e:
                continue
            item["competitor"] = q._comp_dict(e)
        else:
            item["team"] = q._team_dict(teams.get(st.team_id))
            item["members"] = [q._comp_dict(e) | {"team": None} for e in entries.values()
                               if e.team_id == st.team_id and e.competitor_id in scorers]
        out.append(item)
    return {"season": season.year, "category": cat, "kind": "teams" if k == StandingKind.TEAM else "drivers",
            "after_round": last, "total_rounds": season.total_rounds,
            "rounds": [{"round": r, "name": evs[r].name if r in evs else None,
                        "country_code": evs[r].circuit.country_code if r in evs and evs[r].circuit else None}
                       for r in rounds],
            "rows": out}


# --------------------------------------------------------------------------- #
# Head-to-head
# --------------------------------------------------------------------------- #
@router.get("/h2h")
def head_to_head(series: str, a: str, b: str | None = None, year: int | None = None, category: str | None = None,
                 db: DB = Depends(get_db)):
    s, season, cat = _ctx(db, series, year, category)
    ca = _find_competitor(db, s, a)
    entries = q.entry_map(db, season, cat)
    if ca.id not in entries:
        raise HTTPException(404, f"{ca.full_name} has no {cat} entry in {season.year}")
    if b:
        cb = _find_competitor(db, s, b)
    else:  # default: the team-mate with the most races alongside
        mates = [e for e in entries.values() if e.team_id == entries[ca.id].team_id and e.competitor_id != ca.id]
        if not mates:
            raise HTTPException(400, f"{ca.full_name} has no team-mate; pass ?b=")
        counts = {e.competitor_id: db.scalar(select(Result.id).join(Session).join(Event).where(
            Event.season_id == season.id, Result.competitor_id == e.competitor_id).limit(1)) is not None for e in mates}
        cb = next(e.competitor for e in mates if counts[e.competitor_id])
    if cb.id == ca.id:
        raise HTTPException(400, "Pick two different competitors")
    if cb.id not in entries:
        raise HTTPException(404, f"{cb.full_name} has no {cat} entry in {season.year}")

    ids = (ca.id, cb.id)
    res = db.execute(
        select(Event.round, Event.name, Event.id, Session.type, Result)
        .join(Session, Session.event_id == Event.id).join(Result, Result.session_id == Session.id)
        .where(Event.season_id == season.id, Session.category == cat, Result.competitor_id.in_(ids),
               Session.type.in_([SessionType.RACE, SessionType.SPRINT, SessionType.QUALIFYING]))
    ).all()
    per: dict[int, dict] = {}
    for rnd, name, eid, stype, r in res:
        row = per.setdefault(rnd, {"round": rnd, "event_id": eid, "name": name})
        side = row.setdefault("a" if r.competitor_id == ca.id else "b", {})
        tag = {SessionType.RACE: "race", SessionType.SPRINT: "sprint", SessionType.QUALIFYING: "quali"}[stype]
        side[tag] = r.position
        side[f"{tag}_status"] = r.status.value
        side[f"{tag}_sort"] = r.sort_order
        if stype == SessionType.RACE:
            side["grid"] = r.grid
            side["fastest_lap"] = r.is_fastest_lap
        if stype in RACE_LIKE:
            side["points"] = side.get("points", 0) + r.points

    def duel(row, tag):
        """'a' / 'b' / None — who finished ahead; both must have started (DNS doesn't count)."""
        x, y = row.get("a", {}), row.get("b", {})
        if f"{tag}_sort" not in x or f"{tag}_sort" not in y:
            return None
        if "DNS" in (x.get(f"{tag}_status"), y.get(f"{tag}_status")):
            return None
        if not (x.get(tag) or y.get(tag)):  # neither classified (e.g. both DNF): no winner
            return None
        if tag == "quali" and not (x.get("quali") and y.get("quali")):
            return None
        return "a" if x[f"{tag}_sort"] < y[f"{tag}_sort"] else "b"

    rounds = []
    for rnd in sorted(per):
        row = per[rnd]
        row["race_ahead"], row["quali_ahead"], row["sprint_ahead"] = (duel(row, t) for t in ("race", "quali", "sprint"))
        for side in ("a", "b"):  # sort keys were only needed for the duels
            for k in [k for k in row.get(side, {}) if k.endswith("_sort")]:
                row[side].pop(k)
        rounds.append(row)

    st_rows = db.scalars(select(Standing).where(Standing.season_id == season.id, Standing.category == cat,
                                                Standing.kind == StandingKind.COMPETITOR,
                                                Standing.competitor_id.in_(ids)).order_by(Standing.round)).all()
    prog = {cid: [] for cid in ids}
    latest = {}
    for st in st_rows:
        prog[st.competitor_id].append({"round": st.round, "points": st.points, "position": st.position})
        latest[st.competitor_id] = st

    def side_stats(cid, tag):
        races = [r[tag] for r in rounds if tag in r]
        finishes = [x["race"] for x in races if x.get("race")]
        grids = [x["quali"] for x in races if x.get("quali")]
        st = latest.get(cid)
        return {
            "championship_position": st.position if st else None, "points": st.points if st else 0,
            "wins": st.wins if st else 0, "podiums": st.podiums if st else 0, "poles": st.poles if st else 0,
            "races": sum(1 for x in races if "race_status" in x),
            "dnfs": sum(1 for x in races if x.get("race_status") in ("DNF", "DSQ", "NC")),
            "best_finish": min(finishes) if finishes else None,
            "avg_finish": round(mean(finishes), 2) if finishes else None,
            "avg_quali": round(mean(grids), 2) if grids else None,
            "fastest_laps": sum(1 for x in races if x.get("fastest_lap")),
            "points_finishes": sum(1 for x in races if x.get("points")),
            "race_duels": sum(1 for r in rounds if r["race_ahead"] == tag),
            "quali_duels": sum(1 for r in rounds if r["quali_ahead"] == tag),
            "sprint_duels": sum(1 for r in rounds if r["sprint_ahead"] == tag),
        }

    sa, sb = side_stats(ca.id, "a"), side_stats(cb.id, "b")
    lower_better = {"championship_position", "dnfs", "best_finish", "avg_finish", "avg_quali"}
    labels = [("championship_position", "Championship"), ("points", "Points"), ("wins", "Wins"),
              ("podiums", "Podiums"), ("poles", "Poles"), ("race_duels", "Race head-to-head"),
              ("quali_duels", "Qualifying head-to-head"), ("sprint_duels", "Sprint head-to-head"),
              ("avg_finish", "Average finish"), ("avg_quali", "Average qualifying"), ("best_finish", "Best finish"),
              ("points_finishes", "Points finishes"), ("fastest_laps", "Fastest laps"), ("dnfs", "DNFs")]
    summary = []
    for key, label in labels:
        x, y = sa[key], sb[key]
        if key == "sprint_duels" and not (x or y):
            continue
        better = None
        if x is not None and y is not None and x != y:
            better = ("a" if x < y else "b") if key in lower_better else ("a" if x > y else "b")
        summary.append({"key": key, "label": label, "a": x, "b": y, "better": better,
                        "lower_is_better": key in lower_better})

    ea, eb = entries[ca.id], entries[cb.id]
    return {
        "season": season.year, "category": cat,
        "a": q._comp_dict(ea) | {"headshot_url": ca.headshot_url},
        "b": q._comp_dict(eb) | {"headshot_url": cb.headshot_url},
        "teammates": ea.team_id == eb.team_id,
        "summary": summary,
        "rounds": rounds,
        "progression": {"a": prog[ca.id], "b": prog[cb.id]},
        "coverage": {
            # rounds whose results are in the database at all (F1 may only have the latest weekends loaded)
            "rounds_loaded": len(set(db.scalars(
                select(Event.round).join(Session).join(Result, Result.session_id == Session.id)
                .where(Event.season_id == season.id, Session.category == cat,
                       Session.type.in_([SessionType.RACE, SessionType.QUALIFYING]))))),
            "rounds_compared": len({r["round"] for r in rounds if r.get("race_ahead") or r.get("quali_ahead")}),
            "rounds_completed": max((p["round"] for p in prog[ca.id]), default=0)},
    }

