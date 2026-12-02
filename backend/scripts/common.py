"""Helpers shared by the ingestion scripts (fetch_f1, fetch_motogp, seed_demo)."""

from __future__ import annotations

import logging
import statistics
import sys
import time
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402
from sqlalchemy.orm import Session as DB  # noqa: E402

from app.models import (  # noqa: E402
    Event,
    Season,
    Series,
    Session,
    SessionStatus,
    SessionType,
    SourceFetch,
    Standing,
    StandingKind,
)

log = logging.getLogger("paddock.ingest")


# --------------------------------------------------------------------------- #
# Small utilities
# --------------------------------------------------------------------------- #
def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_naive_utc(dt) -> datetime | None:
    """Accept datetime / pandas Timestamp / ISO string, return naive UTC."""
    if dt is None:
        return None
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    if hasattr(dt, "to_pydatetime"):
        try:
            import pandas as pd

            if pd.isna(dt):
                return None
        except ImportError:
            pass
        dt = dt.to_pydatetime()
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def slugify(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    return "-".join("".join(c if c.isalnum() else " " for c in s.lower()).split())


def text_on(hex_color: str) -> str:
    r, g, b = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    return "#0B0B0F" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.55 else "#FFFFFF"


def shade(hex_color: str, f: float) -> str:
    """Darken (f<1) or lighten (f>1) a #RRGGBB colour."""
    rgb = [int(hex_color[i : i + 2], 16) for i in (1, 3, 5)]
    rgb = [max(0, min(255, round(c * f if f < 1 else c + (255 - c) * (f - 1)))) for c in rgb]
    return "#" + "".join(f"{c:02X}" for c in rgb)


def ms(seconds) -> int | None:
    if seconds is None:
        return None
    try:
        v = float(seconds)
    except (TypeError, ValueError):
        return None
    return None if v != v else int(round(v * 1000))  # NaN check


# --------------------------------------------------------------------------- #
# HTTP with throttling + retry (rate-limit friendly)
# --------------------------------------------------------------------------- #
class HttpSource:
    def __init__(self, base_url: str, min_interval: float = 0.4, timeout: float = 40, retries: int = 5):
        self.client = httpx.Client(base_url=base_url, timeout=timeout,
                                   headers={"User-Agent": "paddock-dashboard/0.2 (+local cache)"})
        self.min_interval = min_interval
        self.retries = retries
        self._last = 0.0
        self.calls = 0

    def get(self, path: str, **params):
        """GET JSON. Returns [] on 404 ("no results"), raises after retries otherwise."""
        delay = 2.0
        for attempt in range(1, self.retries + 1):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.calls += 1
            try:
                r = self.client.get(path, params=params)
            except httpx.TransportError as e:
                log.warning("network error on %s (%s), retry %d", path, e, attempt)
                time.sleep(delay)
                delay *= 2
                continue
            if r.status_code == 404:
                return []
            if r.status_code == 429 or r.status_code >= 500:
                retry_after = float(r.headers.get("Retry-After") or delay)
                log.warning("%s on %s, backing off %.1fs", r.status_code, path, retry_after)
                time.sleep(retry_after)
                delay *= 2
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"Giving up on {path} after {self.retries} attempts")


# --------------------------------------------------------------------------- #
# Fetch bookkeeping (strict caching)
# --------------------------------------------------------------------------- #
def fetched_ok_since(db: DB, source: str, key: str, since: datetime | None) -> bool:
    row = db.scalar(select(SourceFetch).where(SourceFetch.source == source, SourceFetch.resource_key == key))
    return bool(row and row.status == "ok" and (since is None or row.fetched_at >= since))


def record_fetch(db: DB, source: str, key: str, status: str = "ok", error: str | None = None,
                 expires_at: datetime | None = None) -> None:
    row = db.scalar(select(SourceFetch).where(SourceFetch.source == source, SourceFetch.resource_key == key))
    if not row:
        row = SourceFetch(source=source, resource_key=key)
        db.add(row)
    row.fetched_at = utcnow()
    row.status = status
    row.error = (error or "")[:500] or None
    row.expires_at = expires_at


def delete_series(db: DB, slug: str) -> None:
    """Remove a series and everything under it (DB-level ON DELETE CASCADE)."""
    db.execute(delete(Series).where(Series.slug == slug))
    db.execute(delete(SourceFetch).where(SourceFetch.resource_key.like(f"{slug}:%")))
    db.flush()


def is_demo_series(db: DB, slug: str) -> bool:
    season = db.scalar(select(Season).join(Series).where(Series.slug == slug).order_by(Season.year.desc()))
    return bool(season and (season.meta or {}).get("demo"))


# --------------------------------------------------------------------------- #
# Weather forecast (Open-Meteo, free, no key)
# --------------------------------------------------------------------------- #
_WMO = [((0, 1), "Sunny"), ((2, 3, 45, 48), "Cloudy"), ((51, 53, 55, 56, 57, 61, 80), "Showers"),
        ((63, 65, 66, 67, 81, 82, 95, 96, 99), "Wet")]


def _wmo_summary(code: int | None) -> str | None:
    if code is None:
        return None
    for codes, label in _WMO:
        if code in codes:
            return label
    return "Cloudy"


def forecast_for_sessions(sessions: list[Session], lat: float, lon: float) -> int:
    """Fill weather columns of *upcoming* sessions (≤15 days out). Returns sessions updated."""
    now = utcnow()
    todo = [s for s in sessions if s.start_utc > now and s.start_utc < now + timedelta(days=15)]
    if not todo:
        return 0
    try:
        r = httpx.get("https://api.open-meteo.com/v1/forecast", timeout=30, params={
            "latitude": lat, "longitude": lon, "timezone": "UTC", "wind_speed_unit": "kmh",
            "hourly": "temperature_2m,relative_humidity_2m,precipitation_probability,wind_speed_10m,weather_code",
            "start_date": min(s.start_utc for s in todo).date().isoformat(),
            "end_date": max(s.start_utc for s in todo).date().isoformat(),
        })
        r.raise_for_status()
        h = r.json()["hourly"]
    except Exception as e:  # forecast is a nice-to-have; never fail ingestion on it
        log.warning("weather forecast unavailable: %s", e)
        return 0
    idx = {t: i for i, t in enumerate(h["time"])}
    n = 0
    for s in todo:
        i = idx.get(s.start_utc.replace(minute=0, second=0).strftime("%Y-%m-%dT%H:00"))
        if i is None:
            continue
        s.air_temp_c = h["temperature_2m"][i]
        s.humidity_pct = h["relative_humidity_2m"][i]
        s.rain_chance_pct = h["precipitation_probability"][i]
        s.wind_kph = h["wind_speed_10m"][i]
        s.track_temp_c = None
        s.weather_summary = _wmo_summary(h["weather_code"][i])
        s.meta = {**(s.meta or {}), "weather_source": "open-meteo forecast"}
        n += 1
    return n


def median(values):
    vals = [v for v in values if v is not None]
    return round(statistics.median(vals), 1) if vals else None


# --------------------------------------------------------------------------- #
# Standings computed from stored results (fallback when no official feed)
# --------------------------------------------------------------------------- #
def compute_standings(db: DB, season: Season, category: str, events: list[Event]) -> None:
    db.execute(delete(Standing).where(Standing.season_id == season.id, Standing.category == category))
    pts_c, wins_c, pod_c, pole_c = defaultdict(float), defaultdict(int), defaultdict(int), defaultdict(int)
    pts_t, wins_t, pod_t = defaultdict(float), defaultdict(int), defaultdict(int)
    team_of: dict[int, int] = {}
    for ev in sorted(events, key=lambda e: e.round):
        sessions = [s for s in ev.sessions if s.category == category and s.status == SessionStatus.FINISHED]
        if not any(s.type in (SessionType.RACE, SessionType.SPRINT) and s.results for s in sessions):
            continue
        for s in sessions:
            for r in s.results:
                team_of[r.competitor_id] = r.team_id
                if s.type in (SessionType.RACE, SessionType.SPRINT):
                    pts_c[r.competitor_id] += r.points
                    pts_t[r.team_id] += r.points
                if s.type == SessionType.RACE and r.position:
                    if r.position == 1:
                        wins_c[r.competitor_id] += 1
                        wins_t[r.team_id] += 1
                    if r.position <= 3:
                        pod_c[r.competitor_id] += 1
                        pod_t[r.team_id] += 1
                if s.type == SessionType.QUALIFYING and r.position == 1:
                    pole_c[r.competitor_id] += 1
        comps = sorted(team_of, key=lambda c: (-pts_c[c], -wins_c[c], -pod_c[c], c))
        for p, c in enumerate(comps, 1):
            db.add(Standing(season_id=season.id, category=category, kind=StandingKind.COMPETITOR, round=ev.round,
                            event_id=ev.id, competitor_id=c, team_id=team_of[c], position=p, points=pts_c[c],
                            wins=wins_c[c], podiums=pod_c[c], poles=pole_c[c]))
        teams = sorted(set(team_of.values()), key=lambda t: (-pts_t[t], -wins_t[t], t))
        for p, t in enumerate(teams, 1):
            db.add(Standing(season_id=season.id, category=category, kind=StandingKind.TEAM, round=ev.round,
                            event_id=ev.id, team_id=t, position=p, points=pts_t[t], wins=wins_t[t], podiums=pod_t[t]))
