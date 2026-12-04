"""Download F1 track outlines into app/static/tracks/{circuit_slug}.json (committed, served as static files).

    python -m scripts.fetch_tracks            # every circuit on the latest F1 calendar
    python -m scripts.fetch_tracks --year 2026 --force

Outlines come from MultiViewer's public circuit API, keyed by OpenF1's circuit_key. They share OpenF1's
car-position coordinate system, so live dots from /api/f1/live land exactly on the drawn track.
MotoGP needs no download: its official track image URL is stored on the circuit by fetch_motogp.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select  # noqa: E402

from app.db import SessionLocal  # noqa: E402
from app.models import Event, Season, Series  # noqa: E402
from scripts.common import HttpSource  # noqa: E402

log = logging.getLogger("tracks")
OUT = Path(__file__).resolve().parent.parent / "app" / "static" / "tracks"
MAX_POINTS = 500


def thin(xs: list[float], ys: list[float]) -> list[list[int]]:
    step = max(1, len(xs) // MAX_POINTS)
    pts = [[round(x), round(y)] for x, y in zip(xs[::step], ys[::step])]
    if pts and pts[-1] != pts[0]:
        pts.append(pts[0])  # close the loop
    return pts


def outline_from_positions(openf1: HttpSource, meeting_key: int) -> dict | None:
    """Fallback for circuits MultiViewer doesn't have: trace one clean lap of recorded car positions."""
    sessions = [s for s in openf1.get("/sessions", meeting_key=meeting_key) if s.get("session_type") in ("Race", "Qualifying")]
    for s in sessions:
        laps = [lap for lap in openf1.get("/laps", session_key=s["session_key"], lap_number=5)
                if lap.get("date_start") and lap.get("lap_duration") and not lap.get("is_pit_out_lap")]
        if not laps:
            continue
        lap = min(laps, key=lambda x: x["lap_duration"])
        start = lap["date_start"]
        end = (datetime.fromisoformat(start) + timedelta(seconds=lap["lap_duration"])).isoformat()
        pos = [p for p in openf1.get("/location", session_key=s["session_key"], driver_number=lap["driver_number"],
                                     **{"date>": start, "date<": end}) if p["x"] or p["y"]]
        if len(pos) > 100:
            log.info("  outline traced from %s car %s lap 5", s["session_name"], lap["driver_number"])
            return {"x": [p["x"] for p in pos], "y": [p["y"] for p in pos], "rotation": 0, "corners": []}
    return None


def add_sectors(openf1: HttpSource, meeting_key: int, out: dict) -> bool:
    """Mark the finish line and the S1/S2 ends on the outline, from one clean recorded lap.

    Positions at lap start, start + S1 and start + S1 + S2 are matched to the nearest outline point.
    """
    pts = out["points"]
    sessions = [s for s in openf1.get("/sessions", meeting_key=meeting_key) if s.get("session_type") in ("Race", "Qualifying")]
    for s in sessions:
        laps = [lap for lap in openf1.get("/laps", session_key=s["session_key"], lap_number=8)
                if lap.get("date_start") and lap.get("duration_sector_1") and lap.get("duration_sector_2")
                and lap.get("lap_duration") and not lap.get("is_pit_out_lap")]
        if not laps:
            continue
        lap = min(laps, key=lambda x: x["lap_duration"])
        t0 = datetime.fromisoformat(lap["date_start"])
        pos = [p for p in openf1.get("/location", session_key=s["session_key"], driver_number=lap["driver_number"],
                                     **{"date>": (t0 - timedelta(seconds=2)).isoformat(),
                                        "date<": (t0 + timedelta(seconds=lap["lap_duration"] + 2)).isoformat()})
               if p["x"] or p["y"]]
        if len(pos) < 50:
            continue

        def at(t: datetime) -> tuple[float, float]:
            q = min(pos, key=lambda p: abs(datetime.fromisoformat(p["date"]) - t))
            return q["x"], q["y"]

        def nearest(xy) -> int:
            return min(range(len(pts) - 1), key=lambda i: (pts[i][0] - xy[0]) ** 2 + (pts[i][1] - xy[1]) ** 2)

        s1 = timedelta(seconds=lap["duration_sector_1"])
        s2 = s1 + timedelta(seconds=lap["duration_sector_2"])
        out["sectors"] = [nearest(at(t0)), nearest(at(t0 + s1)), nearest(at(t0 + s2))]
        return True
    return False


def sectors_for(openf1: HttpSource, out: dict) -> bool:
    """Try this circuit's meetings, newest first (a new season's round may not have run yet)."""
    for year in range(date.today().year, date.today().year - 3, -1):
        for m in sorted(openf1.get("/meetings", year=year, circuit_key=out["circuit_key"]),
                        key=lambda m: m["date_start"], reverse=True):
            if add_sectors(openf1, m["meeting_key"], out):
                return True
    return False


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--year", type=int, help="season (default: latest F1 season in the database)")
    ap.add_argument("--force", action="store_true", help="re-download outlines that already exist")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    OUT.mkdir(parents=True, exist_ok=True)

    openf1 = HttpSource("https://api.openf1.org/v1", min_interval=0.4)
    mv = HttpSource("https://api.multiviewer.app/api/v1", min_interval=0.5)
    mv.client.headers["User-Agent"] = "Mozilla/5.0 (paddock-dashboard)"

    with SessionLocal() as db:
        q = select(Season).join(Series).where(Series.slug == "f1")
        seasons = db.scalars(q.where(Season.year == args.year) if args.year else q.order_by(Season.year)).all()
        if not seasons:
            sys.exit("No F1 season in the database: run fetch_f1 first")
        done = skipped = 0
        for season in seasons:  # every season's calendar, so past and future years get maps too
            done, skipped = sync_season(db, openf1, mv, season, args.force, done, skipped)
    print(f"Track outlines: {done} written, {skipped} already present -> {OUT}")


def sync_season(db, openf1: HttpSource, mv: HttpSource, season, force: bool, done: int, skipped: int) -> tuple[int, int]:
    events = db.scalars(select(Event).where(Event.season_id == season.id).order_by(Event.round)).all()
    meetings = [m for m in openf1.get("/meetings", year=season.year) if "test" not in (m.get("meeting_name") or "").lower()]
    for ev in events:
        c = ev.circuit
        if not c:
            continue
        path = OUT / f"{c.slug}.json"
        if path.exists() and not force:
            existing = json.loads(path.read_text(encoding="utf-8"))
            if "sectors" not in existing:  # outlines saved before sector support
                if sectors_for(openf1, existing):
                    path.write_text(json.dumps(existing, separators=(",", ":")), encoding="utf-8")
                    log.info("R%s %s: sectors %s", ev.round, ev.name, existing["sectors"])
                    done += 1
                    continue
            skipped += 1
            continue
        # Same weekend = meeting start within 4 days of the event's dates.
        meeting = next((m for m in meetings
                        if abs(date.fromisoformat(m["date_start"][:10]) - ev.start_date) <= timedelta(days=4)), None)
        if not meeting:
            log.warning("R%s %s: no OpenF1 meeting found", ev.round, ev.name)
            continue
        key = meeting["circuit_key"]
        data = None
        for year in (season.year, season.year - 1, season.year - 2):
            data = mv.get(f"/circuits/{key}/{year}")
            if data and data.get("x"):
                break
        if not data or not data.get("x"):
            data = outline_from_positions(openf1, meeting["meeting_key"])
        if not data or not data.get("x"):
            log.warning("R%s %s: no outline for circuit_key %s", ev.round, ev.name, key)
            continue
        out = {
            "circuit": c.slug, "circuit_key": key, "name": data.get("circuitName") or c.name,
            "rotation": data.get("rotation") or 0,
            "points": thin(data["x"], data["y"]),
            "corners": [{"n": t["number"], "x": round(t["trackPosition"]["x"]), "y": round(t["trackPosition"]["y"])}
                        for t in data.get("corners") or []],
        }
        sectors_for(openf1, out)
        path.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
        log.info("R%s %s -> %s (%d points)", ev.round, ev.name, path.name, len(out["points"]))
        done += 1
    return done, skipped


if __name__ == "__main__":
    main()
