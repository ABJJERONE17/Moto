"""Live F1 timing for the dashboard: GET /api/f1/live (track-map dots + timing tower).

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
from collections import defaultdict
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
            elif hit and e.code in (429, 500, 502, 503, 504):
                return hit[1]  # rate-limited or upstream hiccup: serve the last good copy
            else:
                raise
        _cache[key] = (time.time(), data)
        if len(_cache) > 200:  # location keys change every call; keep the cache small
            for k, _ in sorted(_cache.items(), key=lambda kv: kv[1][0])[:100]:
                _cache.pop(k, None)
        return data


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _t(s: str | None) -> float:
    """OpenF1 timestamp -> epoch seconds (0 when missing)."""
    return datetime.fromisoformat(s).timestamp() if s else 0.0


# Live sessions: rows accumulate per session and only the newest slice is fetched on each refresh.
_store: dict[tuple, dict] = {}
_store_lock = threading.Lock()


def _accumulate(path: str, sk: int, date_field: str, key, every: float, overlap: float) -> list[dict]:
    with _store_lock:
        st = _store.setdefault((path, sk), {"rows": {}, "since": None, "t": 0.0})
        if time.time() - st["t"] >= every:
            params = {"session_key": sk, **({f"{date_field}>": st["since"]} if st["since"] else {})}
            for r in _get(path, params, ttl=0):
                st["rows"][key(r)] = r
            newest = max((_t(r.get(date_field)) for r in st["rows"].values()), default=0)
            if newest:
                st["since"] = _iso(datetime.fromtimestamp(newest - overlap, timezone.utc))
            st["t"] = time.time()
        if len(_store) > 40:
            for k in list(_store)[:20]:
                _store.pop(k, None)
        return list(st["rows"].values())


def _feeds(sk: int, live: bool, now: float) -> dict:
    """Every timing feed for a session. Live: incremental + short caches. Finished: whole feed, cached an hour."""
    if live:
        laps = _accumulate("/laps", sk, "date_start", lambda r: (r["driver_number"], r["lap_number"]), 8, 240)
        position = _accumulate("/position", sk, "date", lambda r: (r["driver_number"], r["date"]), 4, 10)
        window = {"date>": _iso(datetime.fromtimestamp(now - 60, timezone.utc))}
        ttl = {"stints": 15, "pit": 15, "race_control": 6, "weather": 60, "intervals": 4}
    else:
        laps = _get("/laps", {"session_key": sk}, ttl=3600)
        position = _get("/position", {"session_key": sk}, ttl=3600)
        # The intervals feed is ~4 MB a race: take only the 5 minutes before `now` (or before the last lap ended).
        end = min(now, max((_t(r["date_start"]) + (r.get("lap_duration") or 0) for r in laps if r.get("date_start")),
                           default=now))
        window = {"date>": _iso(datetime.fromtimestamp(end - 300, timezone.utc)),
                  "date<": _iso(datetime.fromtimestamp(end + 1, timezone.utc))}
        ttl = dict.fromkeys(("stints", "pit", "race_control", "weather", "intervals"), 3600)
    return {
        "laps": laps, "position": position,
        "intervals": _get("/intervals", {"session_key": sk, **window}, ttl=ttl["intervals"]),
        "stints": _get("/stints", {"session_key": sk}, ttl=ttl["stints"]),
        "pit": _get("/pit", {"session_key": sk}, ttl=ttl["pit"]),
        "race_control": _get("/race_control", {"session_key": sk}, ttl=ttl["race_control"]),
        "weather": _get("/weather", {"session_key": sk}, ttl=ttl["weather"]),
    }


def _track_status(msgs: list[dict]) -> str:
    """GREEN / YELLOW / SC / VSC / RED / CHEQUERED from race-control messages (oldest first)."""
    status = "GREEN"
    for m in msgs:
        text, flag, scope = (m.get("message") or "").upper(), m.get("flag"), m.get("scope")
        if m.get("category") == "SafetyCar":
            if "ENDING" in text or "IN THIS LAP" in text:
                status = "SC_ENDING" if status in ("SC", "VSC") else status
            elif "VIRTUAL" in text and "DEPLOYED" in text:
                status = "VSC"
            elif "DEPLOYED" in text:
                status = "SC"
        elif flag == "RED":
            status = "RED"
        elif flag == "CHEQUERED":
            status = "CHEQUERED"
        elif flag in ("GREEN", "CLEAR") and scope == "Track":
            status = "GREEN"
        elif flag in ("YELLOW", "DOUBLE YELLOW") and status == "GREEN":
            status = "YELLOW"
        elif flag == "CLEAR" and status == "YELLOW":
            status = "GREEN"
    return status


def _timing(s: dict, drivers: list[dict], feeds: dict, now: float) -> dict:
    is_race = s.get("session_type") == "Race"          # Race and Sprint
    upto = lambda rows, f="date": [r for r in rows if r.get(f) and _t(r[f]) <= now]  # noqa: E731

    # Laps: started laps give the lap count, finished laps give times and sectors.
    started, done = defaultdict(int), defaultdict(list)
    for r in feeds["laps"]:
        st = _t(r.get("date_start"))
        if r.get("date_start") and st > now:
            continue
        started[r["driver_number"]] = max(started[r["driver_number"]], r["lap_number"])
        if r.get("lap_duration") and st + r["lap_duration"] <= now:
            done[r["driver_number"]].append(r)
    sector_best = [min((lap.get(f"duration_sector_{i}") or 9e9 for laps in done.values() for lap in laps), default=9e9)
                   for i in (1, 2, 3)]
    best = {d: min(lap["lap_duration"] for lap in laps) for d, laps in done.items()}
    overall_best = min(best.values(), default=None)

    pos_latest, pos_first = {}, {}
    for r in sorted(upto(feeds["position"]), key=lambda r: r["date"]):
        pos_first.setdefault(r["driver_number"], r["position"])
        pos_latest[r["driver_number"]] = r["position"]
    gaps = {}
    for r in sorted(upto(feeds["intervals"]), key=lambda r: r["date"]):
        gaps[r["driver_number"]] = r
    pits = defaultdict(list)
    for r in upto(feeds["pit"]):
        pits[r["driver_number"]].append(r)
    stints = defaultdict(list)
    for r in feeds["stints"]:
        stints[r["driver_number"]].append(r)

    rows = []
    for d in drivers:
        n = d["driver_number"]
        lap = started.get(n, 0)
        last = max(done.get(n, []), key=lambda r: r["lap_number"], default=None)
        cur = max((st for st in stints.get(n, []) if (st.get("lap_start") or 1) <= max(lap, 1)),
                  key=lambda st: st["stint_number"], default=None)
        sectors = []
        if last:
            for i in (1, 2, 3):
                v = last.get(f"duration_sector_{i}")
                pb = min((lap_.get(f"duration_sector_{i}") or 9e9 for lap_ in done[n]), default=9e9)
                sectors.append({"t": v, "c": None if v is None else "purple" if v <= sector_best[i - 1]
                                else "green" if v <= pb else "yellow"})
        g = gaps.get(n, {})
        pit_rows = pits.get(n, [])
        in_pit = bool(pit_rows) and now - max(_t(p["date"]) for p in pit_rows) < 30
        b = best.get(n)
        last_name = d.get("last_name") or d.get("broadcast_name") or str(n)
        rows.append({
            "n": n, "code": last_name.replace(" ", "")[:3].upper(), "name": d.get("full_name"),
            "team": d.get("team_name"), "color": "#" + (d.get("team_colour") or "9a9aa6"),
            "pos": pos_latest.get(n), "start": pos_first.get(n) if is_race else None, "lap": lap,
            "gap": g.get("gap_to_leader") if is_race else (round(b - overall_best, 3) if b and overall_best else None),
            "int": g.get("interval") if is_race else None,
            "last": last["lap_duration"] if last else None, "last_pb": bool(last and b and last["lap_duration"] <= b),
            "best": b, "fastest": bool(b and b == overall_best), "sectors": sectors,
            "tyre": (cur or {}).get("compound"),
            "tyre_age": None if not cur else (cur.get("tyre_age_at_start") or 0) + max(0, lap - (cur.get("lap_start") or 1)),
            "pits": len(pit_rows), "in_pit": in_pit,
            "stints": [{"c": st.get("compound"),
                        "laps": max(1, min(st.get("lap_end") or lap, max(lap, 1)) - (st.get("lap_start") or 1) + 1)}
                       for st in sorted(stints.get(n, []), key=lambda st: st["stint_number"])
                       if (st.get("lap_start") or 1) <= max(lap, 1)],
        })
    if s.get("session_type") == "Practice":
        # Practice is classified by best lap; OpenF1's position feed doesn't follow it reliably.
        rows.sort(key=lambda r: r["best"] or 9e9)
        for i, r in enumerate(rows, 1):
            r["pos"] = i if r["best"] else None
    else:
        rows.sort(key=lambda r: (r["pos"] or 99, r["best"] or 9e9))

    code = {r["n"]: r["code"] for r in rows}
    pit_list = sorted((p for ps in pits.values() for p in ps), key=lambda p: p["date"], reverse=True)
    fl = min(((lap_["lap_duration"], d, lap_["lap_number"]) for d, laps in done.items() for lap_ in laps), default=None)
    msgs = sorted(upto(feeds["race_control"]), key=lambda m: m["date"])
    shown = [m for m in msgs if m.get("flag") != "BLUE"]   # blue flags are constant noise
    weather = max(upto(feeds["weather"]), key=lambda w: w["date"], default=None)
    return {
        "type": s.get("session_type"), "lap": max(started.values(), default=0) if is_race else None,
        "status": _track_status(msgs), "rows": rows,
        "fastest": None if not fl else {"code": code.get(fl[1]), "time": fl[0], "lap": fl[2]},
        "pit_stops": [{"code": code.get(p["driver_number"]), "lap": p.get("lap_number"),
                       "dur": p.get("pit_duration") or p.get("lane_duration"), "date": p["date"]} for p in pit_list[:20]],
        "messages": [{"date": m["date"], "lap": m.get("lap_number"), "flag": m.get("flag"),
                      "category": m.get("category"), "text": m.get("message")} for m in reversed(shown[-12:])],
        "weather": None if not weather else {
            "air": weather.get("air_temperature"), "track": weather.get("track_temperature"),
            "humidity": weather.get("humidity"), "rain": bool(weather.get("rainfall")),
            "wind": weather.get("wind_speed")},
    }


def _cars(drivers: list[dict], loc: list[dict]) -> list[dict]:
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
    return sorted(cars, key=lambda c: c["n"])


@router.get("/api/f1/live")
def f1_live(session_key: int | None = None, at: datetime | None = None, full: bool = False):
    """Live timing + car positions for the current session.

    Outside a session: state "idle" with the final timing of the latest session (if within 7 days).
    `session_key` + `at` (UTC) replay a past session at that moment, e.g. for testing.
    """
    real_now = datetime.now(timezone.utc)
    now = at.replace(tzinfo=at.tzinfo or timezone.utc) if at else real_now
    has_key = bool(os.environ.get("OPENF1_USERNAME"))
    try:
        sessions = _get("/sessions", {"session_key": session_key or "latest"}, ttl=30)
    except Locked:
        return {"state": "locked", "has_key": has_key}
    except (URLError, TimeoutError, OSError) as e:
        log.warning("OpenF1 unreachable: %s", e)
        return {"state": "error"}
    if not sessions:
        return {"state": "idle"}
    s = sessions[0]
    start, end = datetime.fromisoformat(s["date_start"]), datetime.fromisoformat(s["date_end"])
    info = {"key": s["session_key"], "name": s["session_name"], "type": s.get("session_type"),
            "circuit_key": s.get("circuit_key"), "circuit": s.get("circuit_short_name"),
            "country": s.get("country_name"), "start_utc": s["date_start"], "end_utc": s["date_end"]}
    running = start - timedelta(minutes=5) <= now <= end + timedelta(minutes=10)
    finished = real_now > end + timedelta(minutes=10)   # data is final (and free) once the session is over
    try:
        drivers = _get("/drivers", {"session_key": s["session_key"]}, ttl=300)
        if not running:
            if not finished or (now - end > timedelta(days=7) and not full):
                return {"state": "idle", "session": info}
            feeds = _feeds(s["session_key"], live=False, now=now.timestamp())
            return {"state": "idle", "session": info, "timing": _timing(s, drivers, feeds, now.timestamp())}
        # Positions arrive a few seconds late: ask for the last 20 s, keep each car's newest point.
        loc = _get("/location", {"session_key": s["session_key"], "date>": _iso(now - timedelta(seconds=20)),
                                 **({"date<": _iso(now)} if at else {})}, ttl=2)
        feeds = _feeds(s["session_key"], live=not finished, now=now.timestamp())
        timing = _timing(s, drivers, feeds, now.timestamp())
    except Locked:
        return {"state": "locked", "session": info, "has_key": has_key}
    except (URLError, TimeoutError, OSError) as e:
        log.warning("OpenF1 unreachable: %s", e)
        return {"state": "error", "session": info}
    return {"state": "live", "session": info, "cars": _cars(drivers, loc), "timing": timing,
            "replay": bool(at)}


@router.get("/api/f1/session-timing")
def f1_session_timing(start: datetime):
    """Timing for the OpenF1 session that starts at `start` (UTC): live while it runs, final afterwards.

    Lets the race-weekend page show a session before the scheduled data update stores its results.
    """
    start = start.replace(tzinfo=start.tzinfo or timezone.utc)
    try:
        sessions = _get("/sessions", {"year": start.year}, ttl=600)
    except Locked:
        return {"state": "locked", "has_key": bool(os.environ.get("OPENF1_USERNAME"))}
    except (URLError, TimeoutError, OSError):
        return {"state": "error"}
    best = min(sessions, key=lambda s: abs(_t(s["date_start"]) - start.timestamp()), default=None)
    if not best or abs(_t(best["date_start"]) - start.timestamp()) > 3 * 3600:
        return {"state": "none"}
    return f1_live(session_key=best["session_key"], full=True)


# --------------------------------------------------------------------------- MotoGP
MGP_LIVE = "https://api.motogp.pulselive.com/motogp/v1/timing-gateway/livetiming-lite"
_mgp: dict = {"t": 0.0, "data": None}
_mgp_lock = threading.Lock()


def _mgp_feed() -> dict | None:
    """MotoGP's free live-timing feed (the one motogp.com's live timing page uses). Undocumented:
    it can change without notice, so every field is read defensively. Cached 3 s for all viewers."""
    with _mgp_lock:
        if _mgp["data"] is not None and time.time() - _mgp["t"] < 3:
            return _mgp["data"]
        try:
            req = Request(MGP_LIVE, headers={"User-Agent": "Mozilla/5.0 (paddock-dashboard)", "Accept": "application/json"})
            with urlopen(req, timeout=8) as r:
                _mgp.update(data=json.load(r), t=time.time())
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as e:
            log.warning("MotoGP live timing unreachable: %s", e)
            if _mgp["data"] is None:
                return None
        return _mgp["data"]


@router.get("/api/motogp/live")
def motogp_live():
    """Live timing tower for whichever MotoGP/Moto2/Moto3 session is on track (or was last)."""
    d = _mgp_feed()
    if not d:
        return {"state": "error"}
    head, ev = d.get("head") or {}, d.get("event") or {}
    finished = str(head.get("session_status_id") or "").upper() == "F"
    rows = []
    for r in sorted((d.get("rider") or {}).values(), key=lambda r: (r.get("order") or 99)):
        surname = (r.get("rider_surname") or "").strip()
        rows.append({
            "pos": r.get("pos") or None, "n": r.get("rider_number"),
            "code": surname.replace(" ", "")[:3].upper() or str(r.get("rider_number") or ""),
            "name": " ".join(x for x in (r.get("rider_name"), surname.title()) if x),
            "team": r.get("team_name"), "color": "#" + (r.get("color") or "9a9aa6"),
            "best": r.get("lap_time") or None, "best_lap": r.get("num_lap"),
            "last": r.get("last_lap_time") or None, "laps": r.get("last_lap"),
            "gap": r.get("gap_first"), "int": r.get("gap_prev"),
            "in_pit": bool(r.get("on_pit")), "status": r.get("status_name"),
        })
    return {
        "state": "finished" if finished else "live",
        "session": {"category": head.get("category"), "name": head.get("session_name"),
                    "short": head.get("session_shortname"), "event": head.get("event_tv_name") or ev.get("name"),
                    "circuit": head.get("circuit_name"), "event_start": ev.get("date_start"),
                    "event_end": ev.get("date_end"), "laps": head.get("num_laps") or None},
        "rows": rows,
    }
