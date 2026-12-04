"""Live F1 car positions for the track map: GET /api/f1/live.

Proxies OpenF1 (https://openf1.org) with short in-process caches, so many viewers cost OpenF1 about one call
every two seconds. Coordinates are OpenF1's track x/y, the same system as the outlines in static/tracks/.

OpenF1 serves data *during* a session only to paying accounts. Set OPENF1_USERNAME and OPENF1_PASSWORD
(Vercel: Project -> Settings -> Environment Variables) to enable live dots. Without them the endpoint
reports state "locked" while a session runs, and the map shows the plain track.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from fastapi import APIRouter

log = logging.getLogger("paddock.live")
router = APIRouter()

BASE = "https://api.openf1.org/v1"
_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()
_token: dict = {"value": None, "expires": 0.0}


class Locked(Exception):
    """OpenF1 refused the request (live data needs an account)."""


def _auth_header() -> dict:
    user, pw = os.environ.get("OPENF1_USERNAME"), os.environ.get("OPENF1_PASSWORD")
    if not (user and pw):
        return {}
    if not _token["value"] or time.time() > _token["expires"] - 60:
        body = urlencode({"username": user, "password": pw}).encode()
        req = Request("https://api.openf1.org/token", data=body,
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urlopen(req, timeout=8) as r:
            tok = json.load(r)
        _token.update(value=tok["access_token"], expires=time.time() + float(tok.get("expires_in", 3600)))
    return {"Authorization": f"Bearer {_token['value']}"}


def _get(path: str, params: dict, ttl: float):
    key = path + "?" + urlencode(sorted(params.items()))
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    with _lock:  # one upstream call at a time; others reuse its result
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        req = Request(f"{BASE}{path}?{urlencode(params)}",
                      headers={"User-Agent": "paddock-dashboard", "Accept": "application/json", **_auth_header()})
        try:
            with urlopen(req, timeout=8) as r:
                data = json.load(r)
        except HTTPError as e:
            if e.code in (401, 403):
                raise Locked from e
            if e.code == 404:
                data = []
            else:
                raise
        _cache[key] = (time.time(), data)
        if len(_cache) > 200:  # location keys change every call; keep the cache small
            for k, _ in sorted(_cache.items(), key=lambda kv: kv[1][0])[:100]:
                _cache.pop(k, None)
        return data


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


@router.get("/api/f1/live")
def f1_live(session_key: int | None = None, at: datetime | None = None):
    """Current positions. `session_key` + `at` (UTC) replay a past session instead, e.g. for testing."""
    now = (at.replace(tzinfo=at.tzinfo or timezone.utc) if at else datetime.now(timezone.utc))
    try:
        sessions = _get("/sessions", {"session_key": session_key or "latest"}, ttl=30)
    except Locked:
        return {"state": "locked", "has_key": bool(os.environ.get("OPENF1_USERNAME"))}
    except (URLError, TimeoutError, OSError) as e:
        log.warning("OpenF1 unreachable: %s", e)
        return {"state": "error"}
    if not sessions:
        return {"state": "idle"}
    s = sessions[0]
    start, end = datetime.fromisoformat(s["date_start"]), datetime.fromisoformat(s["date_end"])
    info = {"key": s["session_key"], "name": s["session_name"], "circuit_key": s.get("circuit_key"),
            "circuit": s.get("circuit_short_name"), "start_utc": s["date_start"], "end_utc": s["date_end"]}
    if not (start - timedelta(minutes=5) <= now <= end + timedelta(minutes=10)):
        return {"state": "idle", "session": info}
    try:
        drivers = _get("/drivers", {"session_key": s["session_key"]}, ttl=300)
        # Positions arrive a few seconds late: ask for the last 20 s, keep each car's newest point.
        loc = _get("/location", {"session_key": s["session_key"], "date>": _iso(now - timedelta(seconds=20)),
                                 **({"date<": _iso(now)} if at else {})}, ttl=2)
    except Locked:
        return {"state": "locked", "session": info, "has_key": bool(os.environ.get("OPENF1_USERNAME"))}
    except (URLError, TimeoutError, OSError) as e:
        log.warning("OpenF1 unreachable: %s", e)
        return {"state": "error", "session": info}
    latest: dict[int, dict] = {}
    for p in loc:
        if (p.get("x") or p.get("y")) and p["date"] >= latest.get(p["driver_number"], {}).get("date", ""):
            latest[p["driver_number"]] = p
    by_num = {d["driver_number"]: d for d in drivers}
    cars = []
    for num, p in latest.items():
        d = by_num.get(num, {})
        last = d.get("last_name") or d.get("broadcast_name") or str(num)
        cars.append({"n": num, "code": last.replace(" ", "")[:3].upper(), "name": d.get("full_name"),
                     "color": "#" + (d.get("team_colour") or "9a9aa6"), "x": p["x"], "y": p["y"]})
    return {"state": "live", "session": info, "cars": sorted(cars, key=lambda c: c["n"]),
            "at": max((p["date"] for p in latest.values()), default=None)}
