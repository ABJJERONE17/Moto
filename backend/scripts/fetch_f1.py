"""
Phase 2: Formula 1 ingestion -> unified SQLite schema.

Sources (all free, no keys):
  * fastf1 ........ season calendar (all session times) + its Ergast/Jolpica client for
                    circuits, official grid/status and per-round championship standings
  * OpenF1 ........ per-session drivers (team colours, headshots), classification, laps,
                    tyre stints, pit stops and track weather
  * Open-Meteo .... forecast for the upcoming weekend's sessions

Since 2026 F1's live-timing archive (which fastf1 uses for laps) requires an F1 account,
lap-level data comes from OpenF1 instead, so no credentials are needed.

Strict caching: every upstream call is logged in `source_fetches`; a finished session is
fetched once and then served from SQLite. Re-run any time; it only fetches what is new.

Usage (from /backend):
    python -m scripts.fetch_f1                    # calendar + latest finished weekend + standings
    python -m scripts.fetch_f1 --latest 3         # last three finished weekends
    python -m scripts.fetch_f1 --rounds 1,2,3
    python -m scripts.fetch_f1 --all              # every finished weekend of the season (slow, ~20 min)
    python -m scripts.fetch_f1 --year 2025 --all
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
import warnings
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, func, insert, select  # noqa: E402
from sqlalchemy.orm import Session as DB  # noqa: E402
from sqlalchemy.orm import selectinload  # noqa: E402

from app.db import BACKEND_DIR, SessionLocal, init_db  # noqa: E402
from app.models import (  # noqa: E402
    Circuit,
    Competitor,
    Event,
    EventStatus,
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
    Team,
)
from scripts.common import (  # noqa: E402
    HttpSource,
    compute_standings,
    delete_series,
    fetched_ok_since,
    forecast_for_sessions,
    is_demo_series,
    median,
    ms,
    record_fetch,
    shade,
    slugify,
    text_on,
    to_naive_utc,
    utcnow,
)

log = logging.getLogger("paddock.f1")
CATEGORY = "F1"
F1_POINTS = {"RACE": [25, 18, 15, 12, 10, 8, 6, 4, 2, 1], "SPRINT": [8, 7, 6, 5, 4, 3, 2, 1]}

# Ergast circuitId -> (IANA tz, lap length km, turns, ISO alpha-2). Facts the feeds don't carry.
CIRCUITS = {
    "albert_park": ("Australia/Melbourne", 5.278, 14, "AU"), "shanghai": ("Asia/Shanghai", 5.451, 16, "CN"),
    "suzuka": ("Asia/Tokyo", 5.807, 18, "JP"), "bahrain": ("Asia/Bahrain", 5.412, 15, "BH"),
    "jeddah": ("Asia/Riyadh", 6.174, 27, "SA"), "miami": ("America/New_York", 5.412, 19, "US"),
    "villeneuve": ("America/Toronto", 4.361, 14, "CA"), "monaco": ("Europe/Monaco", 3.337, 19, "MC"),
    "catalunya": ("Europe/Madrid", 4.657, 14, "ES"), "red_bull_ring": ("Europe/Vienna", 4.318, 10, "AT"),
    "silverstone": ("Europe/London", 5.891, 18, "GB"), "spa": ("Europe/Brussels", 7.004, 19, "BE"),
    "hungaroring": ("Europe/Budapest", 4.381, 14, "HU"), "zandvoort": ("Europe/Amsterdam", 4.259, 14, "NL"),
    "monza": ("Europe/Rome", 5.793, 11, "IT"), "madring": ("Europe/Madrid", 5.474, 22, "ES"),
    "baku": ("Asia/Baku", 6.003, 20, "AZ"), "sepang": ("Asia/Kuala_Lumpur", 5.543, 15, "MY"),
    "marina_bay": ("Asia/Singapore", 4.940, 19, "SG"), "americas": ("America/Chicago", 5.513, 20, "US"),
    "rodriguez": ("America/Mexico_City", 4.304, 17, "MX"), "interlagos": ("America/Sao_Paulo", 4.309, 15, "BR"),
    "vegas": ("America/Los_Angeles", 6.201, 17, "US"), "losail": ("Asia/Qatar", 5.419, 16, "QA"),
    "yas_marina": ("Asia/Dubai", 5.281, 16, "AE"), "imola": ("Europe/Rome", 4.909, 19, "IT"),
}
# Secondary livery colour by team-slug fragment (OpenF1 only provides the primary).
TEAM_SECONDARY = [("racing-bulls", "#FFFFFF"), ("mclaren", "#47C7FC"), ("ferrari", "#FFEB00"), ("red-bull", "#CC1E4A"),
                  ("mercedes", "#565F64"), ("aston", "#CEDC00"), ("alpine", "#FF87BC"), ("williams", "#041E42"),
                  ("haas", "#DA291C"), ("audi", "#C0C0C0"), ("sauber", "#C0C0C0"), ("cadillac", "#1A1A1A")]
FACTORY = ("ferrari", "mercedes", "red-bull-racing", "aston-martin", "audi")

SESSION_MAP = {  # fastf1/OpenF1 session name -> (type, short, default minutes)
    "Practice 1": (SessionType.PRACTICE, "FP1", 60), "Practice 2": (SessionType.PRACTICE, "FP2", 60),
    "Practice 3": (SessionType.PRACTICE, "FP3", 60), "Qualifying": (SessionType.QUALIFYING, "Q", 60),
    "Sprint Qualifying": (SessionType.SPRINT_QUALIFYING, "SQ", 45), "Sprint Shootout": (SessionType.SPRINT_QUALIFYING, "SQ", 45),
    "Sprint": (SessionType.SPRINT, "SPR", 60), "Race": (SessionType.RACE, "RACE", 120),
}
RACE_LIKE = (SessionType.RACE, SessionType.SPRINT)


# --------------------------------------------------------------------------- #
def setup_fastf1():
    import fastf1

    warnings.filterwarnings("ignore", category=FutureWarning)
    cache = BACKEND_DIR / "data" / "fastf1_cache"
    cache.mkdir(parents=True, exist_ok=True)
    fastf1.Cache.enable_cache(str(cache))
    fastf1.set_log_level("ERROR")
    from fastf1.ergast import Ergast

    return fastf1, Ergast(result_type="pandas", auto_cast=True)


def is_set(v) -> bool:
    return v is not None and not (isinstance(v, float) and math.isnan(v)) and str(v) not in ("NaT", "nan", "")


# --------------------------------------------------------------------------- #
# Calendar
# --------------------------------------------------------------------------- #
def ensure_season(db: DB, year: int) -> tuple[Series, Season]:
    if is_demo_series(db, "f1"):
        print("  replacing F1 demo data with real data")
        delete_series(db, "f1")
    series = db.scalar(select(Series).where(Series.slug == "f1"))
    if not series:
        series = Series(slug="f1", name="Formula 1", short_name="F1", categories=[CATEGORY], competitor_label="Driver",
                        team_label="Constructor", primary_color="#E10600")
        db.add(series)
        db.flush()
    season = db.scalar(select(Season).where(Season.series_id == series.id, Season.year == year))
    if not season:
        season = Season(series_id=series.id, year=year, points_system=F1_POINTS)
        db.add(season)
        db.flush()
    season.meta = {"source": "fastf1 + OpenF1 + Jolpica (Ergast)"}
    latest = max(db.scalars(select(Season.year).where(Season.series_id == series.id)))
    for s in db.scalars(select(Season).where(Season.series_id == series.id)):
        s.is_current = s.year == latest
    return series, season


def upsert_circuit(db: DB, row, gmt_offset: str | None = None) -> Circuit:
    cid = row["circuitId"]
    slug = slugify(cid)
    c = db.scalar(select(Circuit).where(Circuit.slug == slug))
    tz, length, turns, cc = CIRCUITS.get(cid, (None, None, None, None))
    if not tz and gmt_offset:  # "03:00:00" -> Etc/GMT-3 (POSIX sign is inverted)
        h = int(gmt_offset.split(":")[0])
        tz = "UTC" if h == 0 else f"Etc/GMT{'-' if h > 0 else '+'}{abs(h)}"
    if not c:
        c = Circuit(slug=slug, name=row["circuitName"])
        db.add(c)
    c.name = row["circuitName"]
    c.short_name = row["locality"]
    c.locality = row["locality"]
    c.country = row["country"]
    c.country_code = cc or c.country_code
    c.latitude = float(row["lat"])
    c.longitude = float(row["long"])
    c.timezone = tz or c.timezone
    c.length_km = length or c.length_km
    c.turns = turns or c.turns
    c.meta = {**(c.meta or {}), "ergast_id": cid}
    db.flush()
    return c


def sync_calendar(db: DB, fastf1, ergast, season: Season) -> list[Event]:
    sched = fastf1.get_event_schedule(season.year, include_testing=False)
    circuits = {int(r["round"]): r for _, r in ergast.get_race_schedule(season.year).iterrows()}
    now = utcnow()
    events = []
    for _, e in sched.iterrows():
        rnd = int(e["RoundNumber"])
        ev = db.scalar(select(Event).where(Event.season_id == season.id, Event.round == rnd))
        if not ev:
            ev = Event(season_id=season.id, round=rnd, slug="", name="", start_date=now.date(), end_date=now.date())
            db.add(ev)
        ev.name = e["EventName"]
        ev.slug = slugify(e["EventName"])
        ev.official_name = e["OfficialEventName"]
        ev.is_sprint_weekend = str(e["EventFormat"]).startswith("sprint")
        if rnd in circuits:
            ev.circuit_id = upsert_circuit(db, circuits[rnd]).id
        db.flush()

        existing = {s.name: s for s in db.scalars(select(Session).where(Session.event_id == ev.id))}
        starts = []
        for i in range(1, 6):
            name = e.get(f"Session{i}")
            start = to_naive_utc(e.get(f"Session{i}DateUtc"))
            if not is_set(name) or start is None or name not in SESSION_MAP:
                continue
            stype, short, mins = SESSION_MAP[name]
            s = existing.get(name)
            if not s:
                s = Session(event_id=ev.id, category=CATEGORY, type=stype, name=name, short_name=short, start_utc=start)
                db.add(s)
            s.start_utc = start
            s.end_utc = s.end_utc if (s.external_ids or {}).get("openf1_session_key") else start + timedelta(minutes=mins)
            s.status = SessionStatus.FINISHED if s.end_utc <= now else SessionStatus.SCHEDULED
            starts.append(start)
        if starts:
            ev.start_date, ev.end_date = min(starts).date(), max(starts).date()
        db.flush()
        db.refresh(ev)
        race = next((s for s in ev.sessions if s.type == SessionType.RACE), None)
        if race and not race.scheduled_laps and ev.circuit and ev.circuit.length_km:
            race.scheduled_laps = 78 if ev.circuit.slug == "monaco" else math.ceil(305 / ev.circuit.length_km)
        ev.status = EventStatus.COMPLETED if race and race.status == SessionStatus.FINISHED else EventStatus.SCHEDULED
        events.append(ev)
    db.flush()
    return events


# --------------------------------------------------------------------------- #
# Entities from OpenF1 /drivers
# --------------------------------------------------------------------------- #
def upsert_team(db: DB, season: Season, name: str, colour: str | None) -> Team:
    slug = slugify(name)
    t = db.scalar(select(Team).where(Team.season_id == season.id, Team.category == CATEGORY, Team.slug == slug))
    if not t:
        t = Team(season_id=season.id, category=CATEGORY, slug=slug, name=name, short_name=name)
        db.add(t)
    primary = f"#{colour.upper()}" if colour and len(colour) == 6 else (t.primary_color or "#888888")
    t.name = name
    t.short_name = name.replace(" F1 Team", "").replace(" Racing", "") if name != "Racing Bulls" else name
    t.primary_color = primary
    t.secondary_color = next((c for frag, c in TEAM_SECONDARY if frag in slug), shade(primary, 0.55))
    t.text_on_primary = text_on(primary)
    t.is_factory = slug in FACTORY
    db.flush()
    return t


def upsert_competitor(db: DB, series: Series, first: str, last: str, code: str | None, **extra) -> Competitor:
    slug = slugify(f"{first} {last}")
    c = db.scalar(select(Competitor).where(Competitor.series_id == series.id, Competitor.slug == slug))
    if not c and code:  # same driver, slightly different name spelling between feeds
        c = db.scalar(select(Competitor).where(Competitor.series_id == series.id, Competitor.code == code))
    if not c:
        c = Competitor(series_id=series.id, slug=slug, first_name=first, last_name=last)
        db.add(c)
    c.first_name, c.last_name = first, last
    c.code = code or c.code
    for k, v in extra.items():
        if v:
            setattr(c, k, v)
    db.flush()
    return c


def ensure_entry(db: DB, season: Season, comp: Competitor, team: Team, number: int | None) -> None:
    e = db.scalar(select(SeasonEntry).where(SeasonEntry.season_id == season.id, SeasonEntry.competitor_id == comp.id,
                                            SeasonEntry.team_id == team.id))
    if not e:
        db.add(SeasonEntry(season_id=season.id, competitor_id=comp.id, team_id=team.id, category=CATEGORY, number=number))
    elif number:
        e.number = number
    db.flush()


def load_drivers(db, src, series, season, session_key) -> dict[int, tuple[int, int]]:
    """driver_number -> (competitor_id, team_id)"""
    out = {}
    for d in src.get("/drivers", session_key=session_key):
        if not d.get("team_name"):
            continue
        team = upsert_team(db, season, d["team_name"], d.get("team_colour"))
        last = (d.get("last_name") or d["full_name"].split()[-1]).title() if (d.get("last_name") or "").isupper() else (d.get("last_name") or d["full_name"].split()[-1])
        comp = upsert_competitor(db, series, d.get("first_name") or d["full_name"].split()[0], last, d.get("name_acronym"),
                                 headshot_url=d.get("headshot_url"), country_code=d.get("country_code"))
        comp.external_ids = {**(comp.external_ids or {}), "openf1_number": d["driver_number"]}
        ensure_entry(db, season, comp, team, d["driver_number"])
        out[d["driver_number"]] = (comp.id, team.id)
    return out


# --------------------------------------------------------------------------- #
# One session
# --------------------------------------------------------------------------- #
def ergast_grid(ergast, year: int, rnd: int, stype: SessionType) -> dict[str, dict]:
    """driverCode -> {grid, status} from Jolpica (OpenF1 has no 2026 starting grid)."""
    try:
        fn = ergast.get_race_results if stype == SessionType.RACE else ergast.get_sprint_results
        resp = ergast_call(fn, season=year, round=rnd)
        if not resp.content:
            return {}
        return {r["driverCode"]: {"grid": int(r["grid"]) if is_set(r["grid"]) and int(r["grid"]) > 0 else None,
                                  "status": r["status"]} for _, r in resp.content[0].iterrows()}
    except Exception as e:
        log.warning("ergast grid unavailable for R%s: %s", rnd, e)
        return {}


def ingest_session(db: DB, src: HttpSource, ergast, series: Series, season: Season, ev: Event, sess: Session,
                   key: int, laps_mode: str) -> str:
    stype = sess.type
    drivers = load_drivers(db, src, series, season, key)
    results = src.get("/session_result", session_key=key)
    if not results:
        return "no results yet"
    for r in results:  # positions can be codes like "RT" (no time set) -> unclassified
        p = r.get("position")
        if p is not None and not isinstance(p, int):
            r["position_text"], r["position"] = str(p), (int(p) if str(p).isdigit() else None)
    want_laps = laps_mode == "all" or (laps_mode == "race" and stype in (*RACE_LIKE, SessionType.QUALIFYING))
    laps = src.get("/laps", session_key=key) if want_laps or stype in RACE_LIKE else []
    stints = src.get("/stints", session_key=key) if want_laps else []
    pits = src.get("/pit", session_key=key) if stype in RACE_LIKE else []
    weather = src.get("/weather", session_key=key)

    for model in (Result, Lap, Stint):
        db.execute(delete(model).where(model.session_id == sess.id))

    # ---- per-driver lap aggregates
    max_lap = {r["driver_number"]: r.get("number_of_laps") for r in results} if stype in RACE_LIKE else {}
    by_drv: dict[int, list[dict]] = defaultdict(list)
    for lap in laps:
        num = lap["driver_number"]
        if num in drivers and not (max_lap.get(num) and lap["lap_number"] > max_lap[num]):  # drop post-flag laps
            by_drv[num].append(lap)
    best = {n: min((l["lap_duration"] for l in ls if l.get("lap_duration")), default=None) for n, ls in by_drv.items()}
    best_n = {n: next((l["lap_number"] for l in ls if l.get("lap_duration") == best[n]), None) for n, ls in by_drv.items()}
    vmax = {n: max((l.get("st_speed") or 0 for l in ls), default=0) or None for n, ls in by_drv.items()}
    fastest_drv = min((n for n in best if best[n]), key=lambda n: best[n], default=None)
    pit_count = defaultdict(int)
    pit_laps = defaultdict(set)
    for p in pits:
        pit_count[p["driver_number"]] += 1
        if p.get("lap_number"):
            pit_laps[p["driver_number"]].add(p["lap_number"])

    # ---- classification
    grid = ergast_grid(ergast, season.year, ev.round, stype) if stype in RACE_LIKE else {}
    code_of = {num: db.get(Competitor, cid).code for num, (cid, _) in drivers.items()}
    leader_laps = max((r.get("number_of_laps") or 0 for r in results if r.get("position") == 1), default=0)
    pole_best = None
    rows = sorted(results, key=lambda r: (r.get("position") is None, r.get("position") or 0))
    for i, r in enumerate(rows, 1):
        num = r["driver_number"]
        if num not in drivers:
            continue
        cid, tid = drivers[num]
        pos = r.get("position")
        status = (ResultStatus.DSQ if r.get("dsq") else ResultStatus.DNS if r.get("dns") else
                  ResultStatus.DNF if r.get("dnf") else ResultStatus.FINISHED if pos else ResultStatus.NC)
        res = Result(session_id=sess.id, competitor_id=cid, team_id=tid, position=pos, sort_order=i, status=status,
                     status_detail=r.get("position_text"),
                     laps_completed=r.get("number_of_laps"), best_lap_ms=ms(best.get(num)), best_lap_number=best_n.get(num),
                     top_speed_kph=vmax.get(num), meta={})
        dur, gap = r.get("duration"), r.get("gap_to_leader")
        if stype in RACE_LIKE:
            g = grid.get(code_of.get(num), {})
            res.grid = g.get("grid")
            res.status_detail = g.get("status") or res.status_detail
            res.points = float(r.get("points") or 0)
            res.pit_stops = pit_count.get(num, 0)
            res.is_fastest_lap = num == fastest_drv
            if pos == 1:
                res.total_time_ms, res.gap_to_leader_ms = ms(dur), 0
            elif status == ResultStatus.FINISHED:
                if isinstance(gap, (int, float)):
                    res.gap_to_leader_ms = ms(gap)
                    res.total_time_ms = ms(dur)
                res.laps_behind = max(0, leader_laps - (r.get("number_of_laps") or leader_laps)) if not isinstance(gap, (int, float)) else 0
        else:  # practice / qualifying: duration may be [Q1, Q2, Q3]
            parts = dur if isinstance(dur, list) else [dur]
            valid = [p for p in parts if p]
            res.best_lap_ms = ms(min(valid)) if valid else res.best_lap_ms
            if isinstance(dur, list):
                res.meta = {f"q{j}_ms": ms(p) for j, p in enumerate(dur, 1)}
            if pos == 1:
                pole_best = res.best_lap_ms
            if pole_best and res.best_lap_ms:
                res.gap_to_leader_ms = res.best_lap_ms - pole_best
        db.add(res)

    # ---- laps (+ running position for races) and stints
    stint_of = defaultdict(list)
    for st in stints:
        if st["driver_number"] in drivers:
            stint_of[st["driver_number"]].append(st)
            db.add(Stint(session_id=sess.id, competitor_id=drivers[st["driver_number"]][0], stint_number=st["stint_number"],
                         compound=st.get("compound"), lap_start=st.get("lap_start") or 1, lap_end=st.get("lap_end"),
                         tyre_age_at_start=st.get("tyre_age_at_start") or 0))

    if want_laps and laps:
        positions = {}
        if stype in RACE_LIKE:
            ends = defaultdict(list)  # lap_number -> [(crossing time, driver)]
            for num, ls in by_drv.items():
                ls.sort(key=lambda l: l["lap_number"])
                for j, l in enumerate(ls):
                    start = to_naive_utc(l.get("date_start"))
                    end = (start + timedelta(seconds=l["lap_duration"])) if start and l.get("lap_duration") else (
                        to_naive_utc(ls[j + 1].get("date_start")) if j + 1 < len(ls) else None)
                    if end:
                        ends[l["lap_number"]].append((end, num))
            for n, lst in ends.items():
                for p, (_, num) in enumerate(sorted(lst), 1):
                    positions[(num, n)] = p
        lap_rows = []
        for num, ls in by_drv.items():
            for l in ls:
                n = l["lap_number"]
                st = next((s for s in stint_of.get(num, []) if (s.get("lap_start") or 1) <= n <= (s.get("lap_end") or 999)), None)
                lap_rows.append(dict(
                    session_id=sess.id, competitor_id=drivers[num][0], lap_number=n, lap_time_ms=ms(l.get("lap_duration")),
                    position=positions.get((num, n)), sector1_ms=ms(l.get("duration_sector_1")),
                    sector2_ms=ms(l.get("duration_sector_2")), sector3_ms=ms(l.get("duration_sector_3")), sector4_ms=None,
                    top_speed_kph=l.get("st_speed"), compound=st.get("compound") if st else None,
                    tyre_age_laps=((st.get("tyre_age_at_start") or 0) + n - (st.get("lap_start") or 1)) if st else None,
                    is_pit_in=n in pit_laps.get(num, ()), is_pit_out=bool(l.get("is_pit_out_lap")),
                    is_personal_best=l.get("lap_duration") is not None and l.get("lap_duration") == best.get(num),
                    is_deleted=False, meta={},
                ))
        if lap_rows:
            db.execute(insert(Lap), lap_rows)

    # ---- session metadata + weather
    if stype in RACE_LIKE and leader_laps:
        sess.completed_laps = leader_laps
        sess.scheduled_laps = sess.scheduled_laps or leader_laps
    if weather:
        sess.air_temp_c = median(w.get("air_temperature") for w in weather)
        sess.track_temp_c = median(w.get("track_temperature") for w in weather)
        sess.humidity_pct = median(w.get("humidity") for w in weather)
        ws = median(w.get("wind_speed") for w in weather)
        sess.wind_kph = round(ws * 3.6, 1) if ws is not None else None
        sess.is_wet = any(w.get("rainfall") for w in weather)
        sess.weather_summary = "Wet" if sess.is_wet else "Dry"
        sess.rain_chance_pct = None
    return f"{len(rows)} classified, {sum(map(len, by_drv.values())) if want_laps else 0} laps"


def ingest_weekend(db: DB, src: HttpSource, ergast, series: Series, season: Season, ev: Event,
                   meetings: list[dict], laps_mode: str, force: bool) -> None:
    race = next((s for s in ev.sessions if s.type == SessionType.RACE), None)
    day = (race.start_utc if race else datetime.combine(ev.end_date, datetime.min.time())).date()
    meeting = next((m for m in meetings if to_naive_utc(m["date_start"]).date() <= day <= to_naive_utc(m["date_end"]).date()
                    and not m.get("is_cancelled")), None)
    if not meeting:
        print(f"  R{ev.round} {ev.name}: no OpenF1 meeting found")
        return
    ev.external_ids = {**(ev.external_ids or {}), "openf1_meeting_key": meeting["meeting_key"]}
    of_sessions = {s["session_name"]: s for s in src.get("/sessions", meeting_key=meeting["meeting_key"])}
    print(f"  R{ev.round} {ev.name}")
    for sess in ev.sessions:
        ofs = of_sessions.get(sess.name)
        if not ofs:
            continue
        sess.external_ids = {**(sess.external_ids or {}), "openf1_session_key": ofs["session_key"]}
        sess.start_utc, sess.end_utc = to_naive_utc(ofs["date_start"]), to_naive_utc(ofs["date_end"])
        if sess.end_utc > utcnow():
            continue
        sess.status = SessionStatus.FINISHED
        fkey = f"f1:{season.year}:{ev.round}:{sess.short_name}"
        if not force and fetched_ok_since(db, "openf1", fkey, sess.end_utc + timedelta(hours=3)):
            print(f"    {sess.short_name:<5} cached")
            continue
        try:
            msg = ingest_session(db, src, ergast, series, season, ev, sess, ofs["session_key"], laps_mode)
            record_fetch(db, "openf1", fkey, "ok" if msg != "no results yet" else "pending")
            db.commit()
            print(f"    {sess.short_name:<5} {msg}")
        except Exception as e:  # keep going; the UI shows what we have
            db.rollback()
            record_fetch(db, "openf1", fkey, "error", str(e))
            db.commit()
            print(f"    {sess.short_name:<5} FAILED: {e}")
    if race and race.status == SessionStatus.FINISHED:
        ev.status = EventStatus.COMPLETED


_last_ergast = [0.0]


def ergast_call(fn, **kw):
    """Jolpica allows ~4 req/s and 500 req/h: pace calls and back off on 429."""
    import time

    for attempt in range(5):
        wait = 0.6 - (time.monotonic() - _last_ergast[0])
        if wait > 0:
            time.sleep(wait)
        _last_ergast[0] = time.monotonic()
        try:
            return fn(**kw)
        except Exception as e:
            if "Too Many Requests" not in str(e) or attempt == 4:
                raise
            time.sleep(5 * (attempt + 1))


def season_counts(ergast, year: int):
    """driverCode -> {round: n} for race podiums and qualifying poles, from paged season results."""
    pods, poles = defaultdict(lambda: defaultdict(int)), defaultdict(lambda: defaultdict(int))
    for fn, counter, top in ((ergast.get_race_results, pods, 3), (ergast.get_qualifying_results, poles, 1)):
        try:
            resp = ergast_call(fn, season=year, limit=100)
            while True:
                for desc, df in zip(resp.description.itertuples(), resp.content):
                    for _, r in df.iterrows():
                        if is_set(r["position"]) and int(r["position"]) <= top:
                            counter[r["driverCode"]][int(desc.round)] += 1
                if resp.is_complete:
                    break
                try:
                    resp = ergast_call(resp.get_next_result_page)
                except ValueError as e:  # pager reached the end
                    if "No more data" in str(e):
                        break
                    raise
        except Exception as e:
            log.warning("season %s counts unavailable: %s", fn.__name__, e)
    return pods, poles


# --------------------------------------------------------------------------- #
# Standings (official, per round) with local fallback
# --------------------------------------------------------------------------- #
def sync_standings(db: DB, ergast, series: Series, season: Season, events: list[Event], force: bool) -> str:
    done = [e for e in events if e.status == EventStatus.COMPLETED]
    if not done:
        return "no completed rounds"
    last = max(e.round for e in done)
    by_round = {e.round: e for e in events}
    entries = db.scalars(select(SeasonEntry).where(SeasonEntry.season_id == season.id)
                         .options(selectinload(SeasonEntry.competitor), selectinload(SeasonEntry.team))).all()
    comp_by_code = {e.competitor.code: e for e in entries if e.competitor.code}
    team_by_ctor: dict[str, int] = {}

    pods, poles = season_counts(ergast, season.year)

    def upto(counter, code, rnd):
        return sum(v for r, v in counter[code].items() if r <= rnd)

    try:
        for rnd in range(1, last + 1):
            have = db.scalar(select(Standing.id).where(Standing.season_id == season.id, Standing.round == rnd,
                                                       Standing.category == CATEGORY))
            if have and not force and rnd < last - 1:
                continue
            ds = ergast_call(ergast.get_driver_standings, season=season.year, round=rnd)
            cs = ergast_call(ergast.get_constructor_standings, season=season.year, round=rnd)
            if not ds.content or not cs.content:
                continue
            db.execute(delete(Standing).where(Standing.season_id == season.id, Standing.round == rnd,
                                              Standing.category == CATEGORY))
            ev = by_round.get(rnd)
            for _, r in ds.content[0].iterrows():
                e = comp_by_code.get(r["driverCode"])
                if not e:
                    continue  # driver never seen in an ingested session (e.g. early-season sub)
                for ctor in r["constructorIds"] or []:
                    team_by_ctor.setdefault(ctor, e.team_id)
                cid = e.competitor_id
                db.add(Standing(season_id=season.id, category=CATEGORY, kind=StandingKind.COMPETITOR, round=rnd,
                                event_id=ev.id if ev else None, competitor_id=cid, team_id=e.team_id,
                                position=int(r["position"]) if is_set(r["position"]) else 99, points=float(r["points"]),
                                wins=int(r["wins"]), podiums=upto(pods, r["driverCode"], rnd),
                                poles=upto(poles, r["driverCode"], rnd)))
            for _, r in cs.content[0].iterrows():
                tid = team_by_ctor.get(r["constructorId"])
                if tid is None:
                    continue
                db.add(Standing(season_id=season.id, category=CATEGORY, kind=StandingKind.TEAM, round=rnd,
                                event_id=ev.id if ev else None, team_id=tid,
                                position=int(r["position"]) if is_set(r["position"]) else 99,
                                points=float(r["points"]), wins=int(r["wins"])))
            db.commit()
        record_fetch(db, "jolpica", f"f1:{season.year}:standings")
        return f"official standings through round {last}"
    except Exception as e:
        db.rollback()
        got = db.scalar(select(func.max(Standing.round)).where(Standing.season_id == season.id,
                                                               Standing.category == CATEGORY))
        if got:
            record_fetch(db, "jolpica", f"f1:{season.year}:standings", "error", str(e))
            return f"official standings stored through round {got}; re-run later for the rest ({e.__class__.__name__})"
        log.warning("official standings failed (%s), computing from stored results", e)
        evs = db.scalars(select(Event).where(Event.season_id == season.id)
                         .options(selectinload(Event.sessions).selectinload(Session.results))).all()
        compute_standings(db, season, CATEGORY, list(evs))
        record_fetch(db, "jolpica", f"f1:{season.year}:standings", "fallback", str(e))
        return "standings computed locally (official feed unavailable)"


# --------------------------------------------------------------------------- #
def main() -> None:
    ap = argparse.ArgumentParser(description="Ingest Formula 1 data into the Paddock database.")
    ap.add_argument("--year", type=int, default=utcnow().year)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--latest", type=int, default=1, metavar="N", help="last N finished weekends (default 1)")
    g.add_argument("--rounds", type=str, help="comma-separated round numbers")
    g.add_argument("--all", action="store_true", help="every finished weekend")
    ap.add_argument("--laps", choices=["race", "all", "none"], default="race",
                    help="lap data for race/sprint/quali (default), every session, or none")
    ap.add_argument("--force", action="store_true", help="re-fetch even if cached")
    ap.add_argument("--calendar-only", action="store_true",
                    help="only sync the season's calendar (e.g. next year's, before any race)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")

    fastf1, ergast = setup_fastf1()
    src = HttpSource("https://api.openf1.org/v1", min_interval=0.4)
    init_db()
    with SessionLocal() as db:
        print(f"F1 {a.year}: calendar")
        series, season = ensure_season(db, a.year)
        try:
            events = sync_calendar(db, fastf1, ergast, season)
        except Exception as e:  # schedule not published yet
            events = []
            log.warning("calendar %s unavailable: %s", a.year, e)
        if not events:
            db.rollback()
            print(f"  no {a.year} calendar published yet")
            return
        season.total_rounds = len(events)
        db.commit()
        print(f"  {len(events)} rounds, {sum(e.status == EventStatus.COMPLETED for e in events)} completed")
        if a.calendar_only:
            record_fetch(db, "fastf1", f"f1:{a.year}:calendar")
            db.commit()
            return

        finished = [e for e in events if any(s.status == SessionStatus.FINISHED for s in e.sessions)]
        if a.all:
            targets = finished
        elif a.rounds:
            wanted = {int(x) for x in a.rounds.split(",")}
            targets = [e for e in events if e.round in wanted]
        else:
            targets = finished[-a.latest:]
        if targets:
            print("Sessions (OpenF1)")
            meetings = src.get("/meetings", year=a.year)
            for ev in targets:
                ingest_weekend(db, src, ergast, series, season, ev, meetings, a.laps, a.force)
                db.commit()

        print("Standings (Jolpica)")
        events = db.scalars(select(Event).where(Event.season_id == season.id).order_by(Event.round)
                            .options(selectinload(Event.sessions))).all()
        print("  " + sync_standings(db, ergast, series, season, list(events), a.force))

        nxt = next((e for e in events if e.status != EventStatus.COMPLETED), None)
        if nxt and nxt.circuit and nxt.circuit.latitude is not None:
            n = forecast_for_sessions(list(nxt.sessions), nxt.circuit.latitude, nxt.circuit.longitude)
            print(f"Forecast (Open-Meteo): {nxt.name}, {n} sessions" if n else f"Forecast: {nxt.name} is >15 days out")
        record_fetch(db, "fastf1", f"f1:{a.year}:calendar")
        db.commit()
    print(f"Done. {src.calls} OpenF1 requests.")


if __name__ == "__main__":
    main()
