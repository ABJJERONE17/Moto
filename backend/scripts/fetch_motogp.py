"""Phase 3 — MotoGP / Moto2 / Moto3 ingestion from MotoGP's public Pulselive JSON.

Two feeds on the same host (https://api.motogp.pulselive.com/motogp/v1), no key needed:
  * calendar feed  — /events?seasonYear=Y        (circuits, GP weekends, session times when published)
                   — /categories, /teams         (team colours, rider names with accents, headshots)
  * results feed   — /results/seasons, /results/events, /results/sessions,
                     /results/session/{id}/classification, /results/standings

What it does
  1. Replaces demo MotoGP data (if any), creates the series/season rows.
  2. Syncs the calendar for the results season and the following one. Sessions whose times are not
     published yet get the standard weekend timetable in circuit-local time, flagged `provisional`.
  3. For every finished GP weekend: practice, combined qualifying (Q2 then Q1), sprint, warm-up and race
     classifications for each class, with weather, best laps, fastest lap and the circuit lap record.
  4. Per-round standings rebuilt from race + sprint results, the final round checked against the official table.
  5. Open-Meteo forecast for the next weekend (≤15 days out).

Pulselive publishes no lap-by-lap JSON (only PDFs), so MotoGP has no Lap rows; the pace card says so.

Usage (from backend/):
    python -m scripts.fetch_motogp                  # latest season: all finished rounds not cached yet
    python -m scripts.fetch_motogp --rounds 21,22   # only these rounds
    python -m scripts.fetch_motogp --year 2025 --force
"""

from __future__ import annotations

import argparse
import logging
import re
import time
import zoneinfo
from datetime import date, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session as DB
from sqlalchemy.orm import selectinload

from scripts.common import (
    HttpSource,
    compute_standings,
    delete_series,
    fetched_ok_since,
    forecast_for_sessions,
    is_demo_series,
    record_fetch,
    shade,
    slugify,
    text_on,
    to_naive_utc,
    utcnow,
)
from scripts.seed_demo import MOTOGP_POINTS, MOTOGP_WEEKEND

from app.db import SessionLocal, init_db
from app.models import (
    Circuit,
    Competitor,
    Event,
    EventStatus,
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
    Team,
)

log = logging.getLogger("paddock.motogp")
API = "https://api.motogp.pulselive.com/motogp/v1"
SOURCE = "pulselive"
CLASSES = ("MotoGP", "Moto2", "Moto3")
ACRONYM = {"MGP": "MotoGP", "MT2": "Moto2", "MT3": "Moto3"}
TIMING_ID = {3: "MotoGP", 2: "Moto2", 1: "Moto3"}

# short code -> (type, display name). "Q" is Q1+Q2 combined into one grid-order classification.
SESSION_MAP = {
    "FP1": (SessionType.PRACTICE, "Free Practice 1"),
    "PR": (SessionType.PRACTICE, "Practice"),
    "FP2": (SessionType.PRACTICE, "Free Practice 2"),
    "Q": (SessionType.QUALIFYING, "Qualifying"),
    "SPR": (SessionType.SPRINT, "Tissot Sprint"),
    "WUP": (SessionType.WARMUP, "Warm Up"),
    "RACE": (SessionType.RACE, "Race"),
}
ORDER = list(SESSION_MAP)
MINUTES = {cat: {short: mins for _, _, mins, _, _, short in tpl} for cat, tpl in MOTOGP_WEEKEND.items()}

# Pulselive's own team colours are often a placeholder #262626, invisible on a dark UI.
# Curated accents for the premier class (slug fragment -> primary, secondary, short name).
TEAM_STYLE = [
    ("ducati-lenovo", "#D40000", "#FFFFFF", "Ducati Lenovo"),
    ("gresini", "#6CB4E4", "#E0007A", "Gresini"),
    ("vr46", "#FFE600", "#1A1A1A", "VR46"),
    ("aprilia-racing", "#8B5CF6", "#B01E3C", "Aprilia"),
    ("trackhouse", "#4D7CFE", "#F2A900", "Trackhouse"),
    ("ktm-factory", "#FF6600", "#1B2A4A", "KTM"),
    ("ktm-tech3", "#3E63DD", "#FF6600", "Tech3"),
    ("monster-energy-yamaha", "#1E5BC6", "#0B0B0F", "Yamaha"),
    ("yamaha-factory-racing", "#5B8DEF", "#0B0B0F", "Yamaha Test"),
    ("pramac", "#8E4FC9", "#1E5BC6", "Pramac"),
    ("honda-hrc", "#E4002B", "#F2F2F2", "Honda HRC"),
    ("lcr", "#00A0E0", "#E4002B", "LCR"),
]
FALLBACK_COLOURS = ["#F2A900", "#00B3A4", "#E23D28", "#3A7BD5", "#9BE15D", "#FF7EB6", "#C9A227", "#7C5CFF",
                    "#5BC0EB", "#FF8C42", "#2EC4B6", "#E07BE0", "#A3D977", "#F25F5C"]
FACTORY = ("ducati-lenovo", "aprilia-racing", "ktm-factory", "monster-energy-yamaha", "honda-hrc")
SMALL_WORDS = {"of", "the", "and", "de", "la", "del", "di"}


# --------------------------------------------------------------------------- #
# Parsing helpers
# --------------------------------------------------------------------------- #
def parse_time(s) -> int | None:
    """'40:46.900' / '01:29.458' / '1:02:03.456' / '0.123' -> ms."""
    if s in (None, "", "-"):
        return None
    try:
        parts = [float(p) for p in str(s).strip().split(":")]
    except ValueError:
        return None
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return int(round(secs * 1000))


def num(s) -> float | None:
    """'16º' / '59%' / 159 -> float."""
    if s is None:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(s))
    return float(m.group()) if m else None


def title(s: str) -> str:
    words = " ".join(str(s).split()).lower().split(" ")
    return " ".join(w if (i and w in SMALL_WORDS) else w[:1].upper() + w[1:] for i, w in enumerate(words))


def gp_name(raw: str) -> str:
    """'MOTUL GRAND PRIX OF VALENCIA' -> 'Grand Prix of Valencia' (sponsor dropped)."""
    raw = " ".join(raw.split())
    i = raw.upper().find("GRAND PRIX")
    return title(raw[i:] if i >= 0 else raw)


_TZ = {z.lower(): z for z in zoneinfo.available_timezones()}


def iana(tz: str | None, sample_iso: str | None) -> str | None:
    if tz and tz.lower() in _TZ:
        return _TZ[tz.lower()]
    if sample_iso:  # fall back to the fixed offset of the event start
        off = datetime.fromisoformat(sample_iso).utcoffset()
        h = int(off.total_seconds() // 3600) if off else 0
        return "UTC" if h == 0 else f"Etc/GMT{'-' if h > 0 else '+'}{abs(h)}"
    return None


def parse_dt(s: str) -> datetime:
    """Pulselive mixes '+01:00' and '+0100' offsets."""
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s.strip())
    return to_naive_utc(datetime.fromisoformat(s))


def lum(hex_color: str) -> float:
    r, g, b = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


# --------------------------------------------------------------------------- #
# Series / season / reference data
# --------------------------------------------------------------------------- #
def ensure_series(db: DB) -> Series:
    if is_demo_series(db, "motogp"):
        print("  replacing MotoGP demo data with real data")
        delete_series(db, "motogp")
    series = db.scalar(select(Series).where(Series.slug == "motogp"))
    if not series:
        series = Series(slug="motogp", name="MotoGP", short_name="MotoGP", categories=list(CLASSES),
                        competitor_label="Rider", team_label="Team", primary_color="#C8102E")
        db.add(series)
        db.flush()
    return series


def ensure_season(db: DB, series: Series, year: int, current: bool) -> Season:
    season = db.scalar(select(Season).where(Season.series_id == series.id, Season.year == year))
    if not season:
        season = Season(series_id=series.id, year=year, points_system=MOTOGP_POINTS)
        db.add(season)
    season.is_current = current
    season.meta = {**(season.meta or {}), "source": "MotoGP Pulselive"}
    season.meta.pop("demo", None)
    db.flush()
    return season


def team_index(src: HttpSource, year: int) -> tuple[dict, dict]:
    """(rider uuid -> profile, team index) from the calendar feed's /teams. The team index holds
    (cat, slug) -> team and ("rider", cat, rider uuid) -> [official teams of that rider]."""
    riders, teams = {}, {}
    for cat in src.get("/categories", seasonYear=year) or []:
        cname = ACRONYM.get(cat.get("acronym")) or cat["name"].replace("™", "").strip()
        for t in src.get("/teams", categoryUuid=cat["id"], seasonYear=year) or []:
            teams[(cname, slugify(t["name"]))] = t
            for r in t.get("riders") or []:
                teams.setdefault(("rider", cname, r["id"]), []).append(t)
                step = r.get("current_career_step") or {}
                riders[r["id"]] = {
                    "first": (r.get("name") or "").strip(), "last": (r.get("surname") or "").strip(),
                    "code": step.get("short_nickname"), "dob": r.get("birth_date"),
                    "nationality": (r.get("country") or {}).get("name"),
                    "country_code": (r.get("country") or {}).get("iso"),
                    "headshot": ((step.get("pictures") or {}).get("profile") or {}).get("main"),
                }
    return riders, teams


# --------------------------------------------------------------------------- #
# Calendar
# --------------------------------------------------------------------------- #
def upsert_circuit(db: DB, ev: dict) -> Circuit:
    c_raw = ev.get("circuit") or {}
    slug = "motogp-" + slugify(c_raw.get("name") or ev.get("additional_name") or ev["shortname"])
    c = db.scalar(select(Circuit).where(Circuit.slug == slug))
    if not c:
        c = Circuit(slug=slug, name=c_raw.get("name") or ev["name"])
        db.add(c)
    track = next((t for t in c_raw.get("tracks") or [] if t.get("is_active")), None) or \
        next(iter(c_raw.get("tracks") or []), None) or {}
    c.name = c_raw.get("name") or c.name
    c.short_name = title(ev.get("additional_name") or c_raw.get("city") or c.name)
    c.locality = c_raw.get("city") or c.locality
    c.country = c_raw.get("country") or (ev.get("country") or {}).get("name") or c.country
    c.country_code = c_raw.get("iso_code") or (ev.get("country") or {}).get("iso") or c.country_code
    if c_raw.get("lat"):
        c.latitude, c.longitude = float(c_raw["lat"]), float(c_raw["lng"])
    c.timezone = iana(ev.get("time_zone"), ev.get("date_start")) or c.timezone
    if track.get("lenght"):
        c.length_km = round(float(track["lenght"]) / 1000, 3)
    left, right = num(track.get("left_corners")), num(track.get("right_corners"))
    if left is not None and right is not None:
        c.left_turns, c.right_turns, c.turns = int(left), int(right), int(left + right)
    if track.get("longest_straight"):
        c.longest_straight_m = int(num(track["longest_straight"]))
    c.meta = {**(c.meta or {}), "pulselive_id": c_raw.get("id"), "constructed": c_raw.get("constructed"),
              "map": ((track.get("assets") or {}).get("simple") or {}).get("path")}
    db.flush()
    return c


def planned_sessions(ev: dict, tz: str) -> tuple[dict, bool]:
    """{(category, short): (start, end)} from published broadcasts, else the standard timetable."""
    out: dict[tuple[str, str], list[datetime]] = {}
    for b in ev.get("broadcasts") or []:
        cat = ACRONYM.get(((b.get("category") or {}).get("acronym") or ""))
        short = b.get("shortname")
        if b.get("type") != "SESSION" or not cat or not short:
            continue
        short = "RACE" if short == "RAC" else ("Q" if short in ("Q1", "Q2") else short)
        if short not in SESSION_MAP:
            continue
        start, end = parse_dt(b["date_start"]), parse_dt(b["date_end"])
        if (cat, short) in out:  # Q1 + Q2 -> one window
            out[(cat, short)] = [min(out[(cat, short)][0], start), max(out[(cat, short)][1], end)]
        else:
            out[(cat, short)] = [start, end]
    if out:
        for (cat, short), (start, end) in out.items():
            if end <= start:  # races are published with end == start
                out[(cat, short)][1] = start + timedelta(minutes=MINUTES[cat].get(short, 45))
        return {k: tuple(v) for k, v in out.items()}, False
    # Not published yet: standard timetable, local time, Friday = first day of the weekend.
    friday = datetime.fromisoformat(ev["date_start"]).date()
    zone = zoneinfo.ZoneInfo(tz)
    for cat, template in MOTOGP_WEEKEND.items():
        for day, hhmm, mins, _type, _name, short in template:
            local = datetime.combine(friday + timedelta(days=day), datetime.strptime(hhmm, "%H:%M").time(), zone)
            start = to_naive_utc(local)
            out[(cat, short)] = [start, start + timedelta(minutes=mins)]
    return {k: tuple(v) for k, v in out.items()}, True


def sync_calendar(db: DB, src: HttpSource, season: Season) -> list[Event]:
    raw = [e for e in src.get("/events", seasonYear=season.year) or [] if e.get("kind") == "GP"]
    raw.sort(key=lambda e: e["date_start"])
    now = utcnow()
    events = []
    for rnd, r in enumerate(raw, 1):
        circuit = upsert_circuit(db, r)
        ev = db.scalar(select(Event).where(Event.season_id == season.id, Event.round == rnd)
                       .options(selectinload(Event.sessions)))
        if not ev:
            ev = Event(season_id=season.id, round=rnd, slug="", name="", start_date=date.today(), end_date=date.today())
            db.add(ev)
        ev.circuit_id = circuit.id
        ev.slug = slugify(r.get("additional_name") or r["shortname"])
        ev.name = gp_name(r["name"])
        ev.official_name = title(r["name"])
        ev.start_date = datetime.fromisoformat(r["date_start"]).date()
        ev.end_date = datetime.fromisoformat(r["date_end"]).date()
        ev.is_sprint_weekend = True
        ev.external_ids = {"pulselive_event": r["id"], "short": r["shortname"]}
        db.flush()
        plan, provisional = planned_sessions(r, circuit.timezone or "UTC")
        laps = {TIMING_ID.get(c.get("category_timing_id")): c for c in r.get("event_categories") or []}
        existing = {(s.category, s.short_name): s for s in ev.sessions}
        for (cat, short), (start, end) in plan.items():
            stype, name = SESSION_MAP[short]
            s = existing.pop((cat, short), None)
            if not s:
                s = Session(event_id=ev.id, category=cat, type=stype, name=name, short_name=short, start_utc=start)
                db.add(s)
            s.type, s.short_name = stype, short
            s.name = "Grand Prix" if (short == "RACE" and cat == "MotoGP") else name
            if not s.results:  # once results exist, keep the times we stored with them
                s.start_utc, s.end_utc = start, end
            if s.status != SessionStatus.CANCELLED:
                s.status = SessionStatus.FINISHED if (s.end_utc or s.start_utc) <= now else SessionStatus.SCHEDULED
            s.meta = {**(s.meta or {}), "provisional": provisional}
            c = laps.get(cat) or {}
            if short == "RACE" and c.get("num_laps"):
                s.scheduled_laps = c["num_laps"]
            if short == "SPR" and c.get("sprint_num_laps"):
                s.scheduled_laps = c["sprint_num_laps"]
        for s in existing.values():  # sessions dropped from the timetable (template replaced by real)
            if not s.results:
                db.delete(s)
        db.flush()
        db.refresh(ev)
        ev.status = (EventStatus.COMPLETED if r.get("status") == "FINISHED" or
                     all(s.status != SessionStatus.SCHEDULED for s in ev.sessions) else EventStatus.SCHEDULED)
        events.append(ev)
    season.total_rounds = len(events)
    db.flush()
    return events


# --------------------------------------------------------------------------- #
# Teams / riders
# --------------------------------------------------------------------------- #
def short_name(name: str, cat: str) -> str:
    short = re.sub(rf"\b({cat}|Team|Racing|MotoGP)\b", "", name, flags=re.I)
    return (" ".join(short.replace(" - ", " ").split()) or name)[:64]


def upsert_team(db: DB, season: Season, cat: str, raw: dict, constructor: str | None, bteams: dict) -> Team:
    slug = slugify(raw["name"])
    t = db.scalar(select(Team).where(Team.season_id == season.id, Team.category == cat, Team.slug == slug))
    if not t:  # same team after a title-sponsor change ("Trackhouse MotoGP Team" -> "SuperFile Trackhouse MotoGP Team")
        t = next((x for x in db.scalars(select(Team).where(Team.season_id == season.id, Team.category == cat))
                  if x.slug in slug or slug in x.slug), None)
        if t:
            t.name = raw["name"]  # rounds are ingested in order, so the latest name wins
            if not any(st[0] in t.slug for st in TEAM_STYLE):
                t.short_name = short_name(raw["name"], cat)
    if t:
        return t
    style = next((s for s in TEAM_STYLE if s[0] in slug), None) if cat == "MotoGP" else None
    b = bteams.get((cat, slug)) or {}
    if style:
        primary, secondary, short = style[1], style[2], style[3]
    else:
        primary = (b.get("color") or "").upper()
        if not re.fullmatch(r"#[0-9A-F]{6}", primary) or lum(primary) < 0.16:
            used = set(db.scalars(select(Team.primary_color).where(Team.season_id == season.id, Team.category == cat)))
            primary = next((c for c in FALLBACK_COLOURS if c not in used), FALLBACK_COLOURS[len(used) % len(FALLBACK_COLOURS)])
        secondary = shade(primary, 0.55)
        short = short_name(raw["name"], cat)
    t = Team(season_id=season.id, category=cat, slug=slug, name=raw["name"], short_name=short[:64],
             manufacturer=constructor, is_factory=any(f in slug for f in FACTORY), primary_color=primary,
             secondary_color=secondary, text_on_primary=text_on(primary),
             logo_url=b.get("picture"), meta={"pulselive_id": raw.get("id")})
    db.add(t)
    db.flush()
    return t


def upsert_rider(db: DB, series: Series, raw: dict, profiles: dict) -> Competitor:
    uid = raw.get("riders_api_uuid") or raw.get("riders_id")
    p = profiles.get(uid) or {}
    first, last = p.get("first"), p.get("last")
    if not (first and last):
        first, _, last = (raw.get("full_name") or "Unknown Rider").strip().partition(" ")
    slug = slugify(f"{first} {last}")
    c = db.scalar(select(Competitor).where(Competitor.series_id == series.id, Competitor.slug == slug))
    if not c:
        c = Competitor(series_id=series.id, slug=slug, first_name=first, last_name=last or first)
        db.add(c)
    number = raw.get("number")
    c.code = p.get("code") or c.code or f"{first[:1]}{(last or first)[:1]}{number or ''}".upper()
    c.nationality = p.get("nationality") or c.nationality or (raw.get("country") or {}).get("name")
    c.country_code = p.get("country_code") or c.country_code or (raw.get("country") or {}).get("iso")
    c.headshot_url = p.get("headshot") or c.headshot_url
    if p.get("dob"):
        c.date_of_birth = date.fromisoformat(p["dob"])
    c.external_ids = {**(c.external_ids or {}), "pulselive": uid}
    db.flush()
    return c


def ensure_entry(db: DB, season: Season, cat: str, comp: Competitor, team: Team, number: int | None) -> None:
    e = db.scalar(select(SeasonEntry).where(SeasonEntry.season_id == season.id, SeasonEntry.competitor_id == comp.id,
                                            SeasonEntry.team_id == team.id))
    if not e:
        db.add(SeasonEntry(season_id=season.id, competitor_id=comp.id, team_id=team.id, category=cat, number=number))
    elif number:
        e.number = number
    db.flush()


# --------------------------------------------------------------------------- #
# Results
# --------------------------------------------------------------------------- #
WEATHER = {"clear": "Sunny", "sunny": "Sunny", "partly-cloudy": "Cloudy", "cloudy": "Cloudy", "overcast": "Cloudy",
           "light-rain": "Showers", "rain": "Wet", "heavy-rain": "Wet"}


def apply_weather(s: Session, cond: dict | None) -> None:
    if not cond:
        return
    s.air_temp_c, s.track_temp_c, s.humidity_pct = num(cond.get("air")), num(cond.get("ground")), num(cond.get("humidity"))
    s.is_wet = (cond.get("track") or "").lower() == "wet"
    w = (cond.get("weather") or "").lower()
    s.weather_summary = "Wet" if s.is_wet else WEATHER.get(w, title(w.replace("-", " ")) or None)
    s.meta = {**(s.meta or {}), "weather_source": "MotoGP timing", "track": cond.get("track")}


def row_status(row: dict) -> tuple[ResultStatus, str | None]:
    st = (row.get("status") or "").upper()
    if row.get("position"):
        return ResultStatus.FINISHED, None
    if "DSQ" in st or "EXC" in st or "BLACK" in st:
        return ResultStatus.DSQ, st
    if "NOT" in st or "DNS" in st:
        return ResultStatus.DNS, st
    if "OUT" in st:
        return ResultStatus.DNF, st
    return ResultStatus.NC, st or None


class WeekendIngest:
    def __init__(self, db: DB, src: HttpSource, series: Series, season: Season, profiles: dict, bteams: dict):
        self.db, self.src, self.series, self.season = db, src, series, season
        self.profiles, self.bteams = profiles, bteams

    def who(self, cat: str, row: dict) -> tuple[Competitor, Team]:
        # Results carry a per-rider, per-round sponsor name ("QJMOTOR - Galfer - MSI", "Pro Honda LCR").
        # Map each rider to their official team from /teams; if they are listed in several (replacements,
        # mid-season moves), pick the one whose name shares most words with this round's entry name.
        raw_team = row["team"]
        uid = row["rider"].get("riders_api_uuid") or row["rider"].get("riders_id")
        cands = self.bteams.get(("rider", cat, uid)) or []
        if cands:
            words = set(slugify(raw_team["name"]).split("-"))
            bt = max(cands, key=lambda t: len(words & set(slugify(t["name"]).split("-"))))
            raw_team = {"name": bt["name"], "id": bt["id"]}
        team = upsert_team(self.db, self.season, cat, raw_team, (row.get("constructor") or {}).get("name"), self.bteams)
        comp = upsert_rider(self.db, self.series, row["rider"], self.profiles)
        ensure_entry(self.db, self.season, cat, comp, team, row["rider"].get("number"))
        return comp, team

    def classification(self, sid: str) -> dict:
        return self.src.get(f"/results/session/{sid}/classification", test="false") or {}

    def session_row(self, ev: Event, cat: str, short: str, start: datetime) -> Session:
        s = next((x for x in ev.sessions if x.category == cat and x.short_name == short), None)
        stype, name = SESSION_MAP[short]
        if not s:
            s = Session(event_id=ev.id, category=cat, type=stype, short_name=short, start_utc=start,
                        name="Grand Prix" if (short == "RACE" and cat == "MotoGP") else name)
            self.db.add(s)
            self.db.flush()
            self.db.refresh(ev)
        s.start_utc = start
        s.end_utc = start + timedelta(minutes=MINUTES[cat].get(short, 45))
        s.status = SessionStatus.FINISHED
        self.db.execute(delete(Result).where(Result.session_id == s.id))
        self.db.flush()
        return s

    def ingest(self, ev: Event, cat: str, rsessions: list[dict]) -> int:
        by_code: dict[str, dict] = {}
        for rs in rsessions:
            t, n = rs["type"], rs.get("number")
            code = f"{t}{n}" if t in ("FP", "Q") and n else ("RACE" if t == "RAC" else t)
            status = (rs.get("status") or "").upper()
            if "CANCEL" in status:  # e.g. Phillip Island 2026: races called off for weather
                short = "Q" if code in ("Q1", "Q2") else {"FP": "FP1"}.get(code, code)
                s = next((x for x in ev.sessions if x.category == cat and x.short_name == short), None)
                if s:
                    s.status = SessionStatus.CANCELLED
                    self.db.execute(delete(Result).where(Result.session_id == s.id))
                continue
            if status not in ("FINISHED", "OFFICIAL", ""):
                continue
            by_code[code] = rs
        grid = {}
        n_rows = 0
        if "Q1" in by_code or "Q2" in by_code:
            grid = self.qualifying(ev, cat, by_code.get("Q1"), by_code.get("Q2"))
            n_rows += len(grid)
        for code, rs in by_code.items():
            short = {"FP": "FP1"}.get(code, code)
            if short not in SESSION_MAP or short == "Q":
                continue
            data = self.classification(rs["id"])
            rows = data.get("classification") or []
            if not rows:
                continue
            s = self.session_row(ev, cat, short, parse_dt(rs["date"]))
            apply_weather(s, rs.get("condition"))
            s.external_ids = {"pulselive_session": rs["id"]}
            if s.type in (SessionType.RACE, SessionType.SPRINT):
                self.race(s, rows, data.get("records") or [], grid)
            else:
                self.timed(s, rows)
            n_rows += len(rows)
        return n_rows

    def timed(self, s: Session, rows: list[dict]) -> None:
        for i, row in enumerate(rows):
            comp, team = self.who(s.category, row)
            st, detail = row_status(row)
            bl = row.get("best_lap") or {}
            self.db.add(Result(
                session_id=s.id, competitor_id=comp.id, team_id=team.id, position=row.get("position"),
                sort_order=row.get("position") or 100 + i, status=st, status_detail=detail,
                laps_completed=row.get("total_laps"), best_lap_ms=parse_time(bl.get("time")),
                best_lap_number=bl.get("number"), top_speed_kph=row.get("top_speed"),
                gap_to_leader_ms=parse_time((row.get("gap") or {}).get("first")) if row.get("position", 0) and row["position"] > 1 else None,
                points=float(row.get("points") or 0)))
        self.db.flush()

    def qualifying(self, ev: Event, cat: str, q1: dict | None, q2: dict | None) -> dict[int, int]:
        """Grid order: Q2 classification, then the Q1 riders who did not progress."""
        c1 = (self.classification(q1["id"]).get("classification") or []) if q1 else []
        c2 = (self.classification(q2["id"]).get("classification") or []) if q2 else []
        if not (c1 or c2):
            return {}
        first = q1 or q2
        s = self.session_row(ev, cat, "Q", parse_dt(first["date"]))
        if q2:
            s.end_utc = parse_dt(q2["date"]) + timedelta(minutes=15)
        apply_weather(s, (q2 or q1).get("condition"))
        s.external_ids = {"pulselive_q1": q1 and q1["id"], "pulselive_q2": q2 and q2["id"]}
        rid = lambda row: row["rider"].get("riders_api_uuid") or row["rider"]["id"]  # noqa: E731
        q1_by = {rid(r): r for r in c1}
        in_q2 = {rid(r) for r in c2}
        ordered = [(r, "Q2") for r in c2 if r.get("position")] + \
                  [(r, "Q1") for r in c1 if rid(r) not in in_q2 and r.get("position")] + \
                  [(r, "Q2") for r in c2 if not r.get("position")] + \
                  [(r, "Q1") for r in c1 if rid(r) not in in_q2 and not r.get("position")]
        pole_ms = parse_time(((ordered[0][0].get("best_lap") or {}).get("time"))) if ordered else None
        grid = {}
        for i, (row, part) in enumerate(ordered, 1):
            comp, team = self.who(cat, row)
            bl = row.get("best_lap") or {}
            best = parse_time(bl.get("time"))
            q1row = q1_by.get(rid(row))
            pos = i if row.get("position") else None
            st, detail = row_status(row)
            self.db.add(Result(
                session_id=s.id, competitor_id=comp.id, team_id=team.id, position=pos, sort_order=i, status=st,
                status_detail=detail, laps_completed=row.get("total_laps"), best_lap_ms=best,
                best_lap_number=bl.get("number"), top_speed_kph=row.get("top_speed"),
                gap_to_leader_ms=(best - pole_ms) if (best and pole_ms and i > 1) else None, points=0,
                meta={"part": part, "q1": (q1row or {}).get("best_lap", {}).get("time"),
                      "q2": (row.get("best_lap") or {}).get("time") if part == "Q2" else None}))
            grid[comp.id] = i
        self.db.flush()
        return grid

    def race(self, s: Session, rows: list[dict], records: list[dict], grid: dict[int, int]) -> None:
        winner = next((r for r in rows if r.get("position") == 1), rows[0])
        s.completed_laps = winner.get("total_laps")
        s.scheduled_laps = s.scheduled_laps or s.completed_laps
        win_ms = parse_time(winner.get("time"))
        if win_ms:
            s.end_utc = s.start_utc + timedelta(milliseconds=win_ms + 5 * 60_000)
        fl = next((r for r in records if r.get("type") == "fastestLap"), None)
        fl_uid = fl and (fl.get("rider") or {}).get("riders_id")
        for i, row in enumerate(rows):
            comp, team = self.who(s.category, row)
            st, detail = row_status(row)
            gap = row.get("gap") or {}
            laps_behind = int(num(gap.get("lap")) or 0)
            pos = row.get("position")
            is_fl = bool(fl_uid and row["rider"].get("riders_api_uuid") == fl_uid)
            self.db.add(Result(
                session_id=s.id, competitor_id=comp.id, team_id=team.id, position=pos, sort_order=pos or 100 + i,
                status=st, status_detail=detail, grid=grid.get(comp.id), laps_completed=row.get("total_laps"),
                total_time_ms=parse_time(row.get("time")) if pos else None,
                gap_to_leader_ms=parse_time(gap.get("first")) if (pos and pos > 1 and not laps_behind) else None,
                laps_behind=laps_behind if (pos and laps_behind) else None,
                best_lap_ms=parse_time(fl["bestLap"]["time"]) if is_fl else None,
                best_lap_number=fl["bestLap"].get("number") if is_fl else None, is_fastest_lap=is_fl,
                points=float(row.get("points") or 0), meta={"average_speed": row.get("average_speed")}))
        rec = next((r for r in records if r.get("type") == "recordLap"), None)
        ev = self.db.get(Event, s.event_id)
        if rec and s.category == "MotoGP" and ev.circuit and rec.get("bestLap", {}).get("time"):
            c = ev.circuit
            c.lap_record_ms = parse_time(rec["bestLap"]["time"])
            c.lap_record_holder = (rec.get("rider") or {}).get("full_name")
            c.lap_record_year = rec.get("year")
        self.db.flush()


def prune_teams(db: DB, season: Season) -> int:
    """Drop entries/teams no result points to (e.g. left over from sponsor-name variants)."""
    used = set(db.execute(select(Result.competitor_id, Result.team_id).join(Session).join(Event)
                          .where(Event.season_id == season.id)).all())
    n = 0
    for e in db.scalars(select(SeasonEntry).where(SeasonEntry.season_id == season.id)):
        if (e.competitor_id, e.team_id) not in used:
            db.delete(e)
            n += 1
    db.flush()
    live = {t for _, t in used}
    db.execute(delete(Standing).where(Standing.season_id == season.id))  # rebuilt right after
    for t in db.scalars(select(Team).where(Team.season_id == season.id)):
        if t.id not in live:
            db.delete(t)
    db.flush()
    return n


# --------------------------------------------------------------------------- #
# Standings
# --------------------------------------------------------------------------- #
def sync_standings(db: DB, src: HttpSource, series: Series, season: Season, season_uuid: str, cat_uuid: str,
                   cat: str, events: list[Event], profiles: dict) -> str:
    compute_standings(db, season, cat, events)
    db.flush()
    last = db.scalar(select(Standing.round).where(Standing.season_id == season.id, Standing.category == cat)
                     .order_by(Standing.round.desc()))
    if last is None:
        return "no results"
    official = (src.get("/results/standings", seasonUuid=season_uuid, categoryUuid=cat_uuid) or {}).get("classification") or []
    if not official:
        return f"computed to R{last} (no official table)"
    rows = {s.competitor_id: s for s in db.scalars(select(Standing).where(
        Standing.season_id == season.id, Standing.category == cat, Standing.kind == StandingKind.COMPETITOR,
        Standing.round == last))}
    diffs = 0
    for o in official:
        uid = o["rider"].get("riders_api_uuid") or o["rider"].get("riders_id")
        p = profiles.get(uid) or {}
        first, last_n = p.get("first"), p.get("last")
        if not (first and last_n):
            first, _, last_n = o["rider"]["full_name"].strip().partition(" ")
        comp = db.scalar(select(Competitor).where(Competitor.series_id == series.id,
                                                  Competitor.slug == slugify(f"{first} {last_n}")))
        st = comp and rows.get(comp.id)
        if not st:
            continue
        if abs(st.points - float(o.get("points") or 0)) > 0.01:
            diffs += 1
        st.points = float(o.get("points") or 0)
        st.position = o.get("position") or st.position
        st.wins = o.get("race_wins") or 0
        st.podiums = o.get("podiums") or 0
    # keep positions dense after applying the official order
    ordered = sorted(rows.values(), key=lambda s: (s.position or 999, -s.points))
    for i, s in enumerate(ordered, 1):
        s.position = i
    return f"R{last}, official table applied" + (f" ({diffs} points differ from computed)" if diffs else ", matches computed")


# --------------------------------------------------------------------------- #
def main() -> None:
    ap = argparse.ArgumentParser(description="Ingest MotoGP / Moto2 / Moto3 from Pulselive into the Paddock DB.")
    ap.add_argument("--year", type=int, help="results season (default: latest season with a finished GP)")
    ap.add_argument("--rounds", help="comma-separated rounds to (re)ingest, default: every finished round not cached")
    ap.add_argument("--classes", default=",".join(CLASSES), help="default: MotoGP,Moto2,Moto3")
    ap.add_argument("--force", action="store_true", help="ignore the fetch cache")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="  %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    classes = [c for c in CLASSES if c in a.classes.split(",")]
    t0 = time.perf_counter()
    src = HttpSource(API, min_interval=0.25)
    init_db()

    seasons = sorted(src.get("/results/seasons"), key=lambda s: s["year"])
    by_year = {s["year"]: s for s in seasons}
    if a.year:
        year = a.year
    else:  # newest season with a finished Grand Prix
        year = None
        for s in reversed(seasons):
            evs = src.get("/results/events", seasonUuid=s["id"], isFinished="true")
            if any(not e.get("test") for e in evs):
                year = s["year"]
                break
    rseason = by_year[year]
    cats = {c["name"].replace("™", "").replace("�", "").strip(): c["id"]
            for c in src.get("/results/categories", seasonUuid=rseason["id"])}
    profiles, bteams = team_index(src, year)

    with SessionLocal() as db:
        series = ensure_series(db)
        # results season + the following one (calendar only, for the countdown)
        season = ensure_season(db, series, year, current=bool(rseason.get("current")))
        events = sync_calendar(db, src, season)
        print(f"  {year}: {len(events)} rounds")
        record_fetch(db, SOURCE, f"motogp:{year}:calendar")
        if year + 1 in by_year:
            nxt = ensure_season(db, series, year + 1, current=bool(by_year[year + 1].get("current")))
            nxt_events = sync_calendar(db, src, nxt)
            prov = sum(1 for e in nxt_events for s in e.sessions if (s.meta or {}).get("provisional"))
            print(f"  {year + 1}: {len(nxt_events)} rounds (calendar{', provisional session times' if prov else ''})")
            record_fetch(db, SOURCE, f"motogp:{year + 1}:calendar")
        db.commit()

        # ---- results -------------------------------------------------------
        revents = {e["short_name"]: e for e in src.get("/results/events", seasonUuid=rseason["id"], isFinished="true")
                   if not e.get("test")}
        wanted = {int(x) for x in a.rounds.split(",")} if a.rounds else None
        ing = WeekendIngest(db, src, series, season, profiles, bteams)
        done = skipped = 0
        for ev in events:
            short = (ev.external_ids or {}).get("short")
            r_ev = revents.get(short)
            if not r_ev or (wanted and ev.round not in wanted):
                continue
            ends = [s.end_utc or s.start_utc for s in ev.sessions]
            since = (max(ends) + timedelta(hours=3)) if ends else None
            for cat in classes:
                key = f"motogp:{year}:{ev.round}:{cat}"
                if not a.force and fetched_ok_since(db, SOURCE, key, since):
                    skipped += 1
                    continue
                try:
                    rs = src.get("/results/sessions", eventUuid=r_ev["id"], categoryUuid=cats[cat])
                    n = ing.ingest(ev, cat, rs)
                    record_fetch(db, SOURCE, key, "ok" if n else "empty")
                    db.commit()
                    done += 1
                    print(f"  R{ev.round:>2} {ev.name:<34} {cat:<6} {n} rows")
                except Exception as e:  # keep going; this weekend is retried next run
                    db.rollback()
                    record_fetch(db, SOURCE, key, "error", str(e))
                    db.commit()
                    log.warning("R%s %s failed: %s", ev.round, cat, e)
        print(f"  results: {done} class-weekends ingested, {skipped} cached")
        if done:
            prune_teams(db, season)
            db.commit()

        # ---- standings -----------------------------------------------------
        db.expire_all()  # sessions/results collections cached during the calendar sync are stale
        events = list(db.scalars(select(Event).where(Event.season_id == season.id).order_by(Event.round)
                                 .options(selectinload(Event.sessions).selectinload(Session.results))))
        for cat in classes:
            msg = sync_standings(db, src, series, season, rseason["id"], cats[cat], cat, events, profiles)
            record_fetch(db, SOURCE, f"motogp:{year}:standings:{cat}")
            db.commit()
            print(f"  standings {cat}: {msg}")

        # ---- forecast for the next weekend ----------------------------------
        nxt_s = db.scalar(select(Session).join(Event).join(Season).where(
            Season.series_id == series.id, Session.start_utc > utcnow()).order_by(Session.start_utc))
        if nxt_s:
            ev = db.scalar(select(Event).where(Event.id == nxt_s.event_id)
                           .options(selectinload(Event.sessions), selectinload(Event.circuit)))
            if ev.circuit and ev.circuit.latitude is not None:
                n = forecast_for_sessions(ev.sessions, ev.circuit.latitude, ev.circuit.longitude)
                print(f"  forecast: {n} sessions of {ev.name}" if n else f"  forecast: {ev.name} is more than 15 days out")
        db.commit()
    print(f"Done in {time.perf_counter() - t0:.0f}s ({src.calls} Pulselive requests)")


if __name__ == "__main__":
    main()
