"""
Demo data seeder — fills the unified schema with a *simulated* F1 and MotoGP
(MotoGP / Moto2 / Moto3) season so the dashboard works before real ingestion
(Phase 2 `fetch_f1.py`, Phase 3 `fetch_motogp.py`) is wired up.

The calendar is anchored to "now": every round before the final one(s) is
completed, and the next round is a few days away, so the countdown always has
something to count to. Results are produced by a lap-by-lap race simulation, so
classification, gaps, lap charts and standings are all mutually consistent.

    python -m scripts.seed_demo          (from /backend)
"""

from __future__ import annotations

import random
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import insert  # noqa: E402

from app.db import SessionLocal, init_db  # noqa: E402
from scripts.common import compute_standings  # noqa: E402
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
    SourceFetch,
    Standing,
    StandingKind,
    Stint,
    Team,
)

RNG = random.Random(2026)

# --------------------------------------------------------------------------- #
# Reference data
# --------------------------------------------------------------------------- #
# slug, name, locality, country, cc, lat, lon, tz, length_km, turns, sprint
F1_CALENDAR = [
    ("albert-park", "Albert Park Circuit", "Melbourne", "Australia", "AU", -37.8497, 144.968, "Australia/Melbourne", 5.278, 14, False, "Australian Grand Prix"),
    ("shanghai", "Shanghai International Circuit", "Shanghai", "China", "CN", 31.3389, 121.220, "Asia/Shanghai", 5.451, 16, True, "Chinese Grand Prix"),
    ("suzuka", "Suzuka International Racing Course", "Suzuka", "Japan", "JP", 34.8431, 136.541, "Asia/Tokyo", 5.807, 18, False, "Japanese Grand Prix"),
    ("bahrain", "Bahrain International Circuit", "Sakhir", "Bahrain", "BH", 26.0325, 50.5106, "Asia/Bahrain", 5.412, 15, False, "Bahrain Grand Prix"),
    ("jeddah", "Jeddah Corniche Circuit", "Jeddah", "Saudi Arabia", "SA", 21.6319, 39.1044, "Asia/Riyadh", 6.174, 27, False, "Saudi Arabian Grand Prix"),
    ("miami", "Miami International Autodrome", "Miami", "United States", "US", 25.9581, -80.2389, "America/New_York", 5.412, 19, True, "Miami Grand Prix"),
    ("montreal", "Circuit Gilles Villeneuve", "Montréal", "Canada", "CA", 45.5000, -73.5228, "America/Toronto", 4.361, 14, True, "Canadian Grand Prix"),
    ("monaco", "Circuit de Monaco", "Monte Carlo", "Monaco", "MC", 43.7347, 7.4206, "Europe/Monaco", 3.337, 19, False, "Monaco Grand Prix"),
    ("catalunya", "Circuit de Barcelona-Catalunya", "Montmeló", "Spain", "ES", 41.5700, 2.2611, "Europe/Madrid", 4.657, 14, False, "Barcelona-Catalunya Grand Prix"),
    ("red-bull-ring", "Red Bull Ring", "Spielberg", "Austria", "AT", 47.2197, 14.7647, "Europe/Vienna", 4.318, 10, False, "Austrian Grand Prix"),
    ("silverstone", "Silverstone Circuit", "Silverstone", "United Kingdom", "GB", 52.0786, -1.0169, "Europe/London", 5.891, 18, True, "British Grand Prix"),
    ("spa", "Circuit de Spa-Francorchamps", "Stavelot", "Belgium", "BE", 50.4372, 5.9714, "Europe/Brussels", 7.004, 19, False, "Belgian Grand Prix"),
    ("hungaroring", "Hungaroring", "Mogyoród", "Hungary", "HU", 47.5789, 19.2486, "Europe/Budapest", 4.381, 14, False, "Hungarian Grand Prix"),
    ("zandvoort", "Circuit Zandvoort", "Zandvoort", "Netherlands", "NL", 52.3888, 4.5409, "Europe/Amsterdam", 4.259, 14, True, "Dutch Grand Prix"),
    ("monza", "Autodromo Nazionale Monza", "Monza", "Italy", "IT", 45.6156, 9.2811, "Europe/Rome", 5.793, 11, False, "Italian Grand Prix"),
    ("madring", "Madring", "Madrid", "Spain", "ES", 40.4650, -3.6150, "Europe/Madrid", 5.474, 22, False, "Spanish Grand Prix"),
    ("baku", "Baku City Circuit", "Baku", "Azerbaijan", "AZ", 40.3725, 49.8533, "Asia/Baku", 6.003, 20, False, "Azerbaijan Grand Prix"),
    ("marina-bay", "Marina Bay Street Circuit", "Singapore", "Singapore", "SG", 1.2914, 103.864, "Asia/Singapore", 4.940, 19, True, "Singapore Grand Prix"),
    ("cota", "Circuit of the Americas", "Austin", "United States", "US", 30.1328, -97.6411, "America/Chicago", 5.513, 20, False, "United States Grand Prix"),
    ("hermanos-rodriguez", "Autódromo Hermanos Rodríguez", "Mexico City", "Mexico", "MX", 19.4042, -99.0907, "America/Mexico_City", 4.304, 17, False, "Mexico City Grand Prix"),
    ("interlagos", "Autódromo José Carlos Pace", "São Paulo", "Brazil", "BR", -23.7036, -46.6997, "America/Sao_Paulo", 4.309, 15, False, "São Paulo Grand Prix"),
    ("las-vegas", "Las Vegas Strip Circuit", "Las Vegas", "United States", "US", 36.1147, -115.173, "America/Los_Angeles", 6.201, 17, False, "Las Vegas Grand Prix"),
    ("lusail", "Lusail International Circuit", "Lusail", "Qatar", "QA", 25.4900, 51.4542, "Asia/Qatar", 5.419, 16, False, "Qatar Grand Prix"),
    ("yas-marina", "Yas Marina Circuit", "Abu Dhabi", "United Arab Emirates", "AE", 24.4672, 54.6031, "Asia/Dubai", 5.281, 16, False, "Abu Dhabi Grand Prix"),
]

MOTOGP_CALENDAR = [
    ("buriram", "Chang International Circuit", "Buriram", "Thailand", "TH", 14.9575, 103.085, "Asia/Bangkok", 4.554, 12, "Thai Grand Prix"),
    ("goiania", "Autódromo Internacional Ayrton Senna", "Goiânia", "Brazil", "BR", -16.7190, -49.1940, "America/Sao_Paulo", 3.835, None, "Brazilian Grand Prix"),
    ("cota", "Circuit of the Americas", "Austin", "United States", "US", 30.1328, -97.6411, "America/Chicago", 5.513, 20, "Grand Prix of the Americas"),
    ("lusail", "Lusail International Circuit", "Lusail", "Qatar", "QA", 25.4900, 51.4542, "Asia/Qatar", 5.380, 16, "Qatar Grand Prix"),
    ("jerez", "Circuito de Jerez – Ángel Nieto", "Jerez", "Spain", "ES", 36.7083, -6.0342, "Europe/Madrid", 4.423, 13, "Spanish Grand Prix"),
    ("le-mans", "Le Mans – Bugatti Circuit", "Le Mans", "France", "FR", 47.9560, 0.2077, "Europe/Paris", 4.185, 14, "French Grand Prix"),
    ("catalunya", "Circuit de Barcelona-Catalunya", "Montmeló", "Spain", "ES", 41.5700, 2.2611, "Europe/Madrid", 4.657, 14, "Catalan Grand Prix"),
    ("mugello", "Autodromo Internazionale del Mugello", "Scarperia", "Italy", "IT", 43.9975, 11.3719, "Europe/Rome", 5.245, 15, "Italian Grand Prix"),
    ("balaton-park", "Balaton Park Circuit", "Balatonfőkajár", "Hungary", "HU", 47.0380, 18.2140, "Europe/Budapest", 4.075, None, "Hungarian Grand Prix"),
    ("brno", "Automotodrom Brno", "Brno", "Czechia", "CZ", 49.2039, 16.4444, "Europe/Prague", 5.403, 14, "Czech Grand Prix"),
    ("assen", "TT Circuit Assen", "Assen", "Netherlands", "NL", 52.9617, 6.5236, "Europe/Amsterdam", 4.542, 18, "Dutch TT"),
    ("sachsenring", "Sachsenring", "Hohenstein-Ernstthal", "Germany", "DE", 50.7917, 12.6886, "Europe/Berlin", 3.671, 13, "German Grand Prix"),
    ("silverstone", "Silverstone Circuit", "Silverstone", "United Kingdom", "GB", 52.0786, -1.0169, "Europe/London", 5.900, 18, "British Grand Prix"),
    ("aragon", "MotorLand Aragón", "Alcañiz", "Spain", "ES", 41.0786, -0.2042, "Europe/Madrid", 5.077, 17, "Aragon Grand Prix"),
    ("misano", "Misano World Circuit Marco Simoncelli", "Misano Adriatico", "San Marino", "SM", 43.9617, 12.6847, "Europe/Rome", 4.226, 16, "San Marino Grand Prix"),
    ("red-bull-ring", "Red Bull Ring", "Spielberg", "Austria", "AT", 47.2197, 14.7647, "Europe/Vienna", 4.348, 10, "Austrian Grand Prix"),
    ("motegi", "Mobility Resort Motegi", "Motegi", "Japan", "JP", 36.5325, 140.2275, "Asia/Tokyo", 4.801, 14, "Japanese Grand Prix"),
    ("mandalika", "Pertamina Mandalika Circuit", "Lombok", "Indonesia", "ID", -8.8950, 116.3050, "Asia/Makassar", 4.301, 17, "Indonesian Grand Prix"),
    ("phillip-island", "Phillip Island Grand Prix Circuit", "Phillip Island", "Australia", "AU", -38.5000, 145.2333, "Australia/Melbourne", 4.448, 12, "Australian Grand Prix"),
    ("sepang", "Petronas Sepang International Circuit", "Sepang", "Malaysia", "MY", 2.7608, 101.7381, "Asia/Kuala_Lumpur", 5.543, 15, "Malaysian Grand Prix"),
    ("portimao", "Autódromo Internacional do Algarve", "Portimão", "Portugal", "PT", 37.2317, -8.6267, "Europe/Lisbon", 4.592, 15, "Portuguese Grand Prix"),
    ("valencia", "Circuit Ricardo Tormo", "Cheste", "Spain", "ES", 39.4892, -0.6264, "Europe/Madrid", 4.005, 14, "Valencian Grand Prix"),
]

# slug, name, short, manufacturer, primary, secondary, factory, [(first, last, code, number, nat, cc, pace_ms)]
F1_TEAMS = [
    ("mclaren", "McLaren Formula 1 Team", "McLaren", "Mercedes", "#FF8000", "#47C7FC", False, [("Lando", "Norris", "NOR", 1, "British", "GB", 0), ("Oscar", "Piastri", "PIA", 81, "Australian", "AU", 90)]),
    ("ferrari", "Scuderia Ferrari HP", "Ferrari", "Ferrari", "#E8002D", "#FFEB00", True, [("Charles", "Leclerc", "LEC", 16, "Monégasque", "MC", 140), ("Lewis", "Hamilton", "HAM", 44, "British", "GB", 260)]),
    ("red-bull", "Oracle Red Bull Racing", "Red Bull", "Red Bull Ford", "#3671C6", "#CC1E4A", True, [("Max", "Verstappen", "VER", 3, "Dutch", "NL", 40), ("Isack", "Hadjar", "HAD", 6, "French", "FR", 380)]),
    ("mercedes", "Mercedes-AMG Petronas F1 Team", "Mercedes", "Mercedes", "#27F4D2", "#565F64", True, [("George", "Russell", "RUS", 63, "British", "GB", 70), ("Kimi", "Antonelli", "ANT", 12, "Italian", "IT", 230)]),
    ("aston-martin", "Aston Martin Aramco F1 Team", "Aston Martin", "Honda", "#229971", "#CEDC00", True, [("Fernando", "Alonso", "ALO", 14, "Spanish", "ES", 520), ("Lance", "Stroll", "STR", 18, "Canadian", "CA", 760)]),
    ("alpine", "BWT Alpine F1 Team", "Alpine", "Mercedes", "#0093CC", "#FF87BC", False, [("Pierre", "Gasly", "GAS", 10, "French", "FR", 600), ("Franco", "Colapinto", "COL", 43, "Argentine", "AR", 820)]),
    ("williams", "Atlassian Williams Racing", "Williams", "Mercedes", "#64C4FF", "#041E42", False, [("Alexander", "Albon", "ALB", 23, "Thai", "TH", 450), ("Carlos", "Sainz", "SAI", 55, "Spanish", "ES", 410)]),
    ("racing-bulls", "Visa Cash App Racing Bulls", "Racing Bulls", "Red Bull Ford", "#6692FF", "#FFFFFF", False, [("Liam", "Lawson", "LAW", 30, "New Zealander", "NZ", 640), ("Arvid", "Lindblad", "LIN", 41, "British", "GB", 780)]),
    ("haas", "MoneyGram Haas F1 Team", "Haas", "Ferrari", "#B6BABD", "#DA291C", False, [("Esteban", "Ocon", "OCO", 31, "French", "FR", 620), ("Oliver", "Bearman", "BEA", 87, "British", "GB", 560)]),
    ("audi", "Audi F1 Team", "Audi", "Audi", "#F50537", "#C0C0C0", True, [("Nico", "Hülkenberg", "HUL", 27, "German", "DE", 700), ("Gabriel", "Bortoleto", "BOR", 5, "Brazilian", "BR", 680)]),
    ("cadillac", "Cadillac Formula 1 Team", "Cadillac", "Ferrari", "#E6E6E6", "#1A1A1A", False, [("Sergio", "Pérez", "PER", 11, "Mexican", "MX", 900), ("Valtteri", "Bottas", "BOT", 77, "Finnish", "FI", 940)]),
]

MOTOGP_TEAMS = [
    ("ducati-lenovo", "Ducati Lenovo Team", "Ducati Lenovo", "Ducati", "#D40000", "#FFFFFF", True, [("Marc", "Márquez", "MM93", 93, "Spanish", "ES", 0), ("Francesco", "Bagnaia", "FB63", 63, "Italian", "IT", 160)]),
    ("gresini", "BK8 Gresini Racing MotoGP", "Gresini", "Ducati", "#6CB4E4", "#E0007A", False, [("Álex", "Márquez", "AM73", 73, "Spanish", "ES", 90), ("Fermín", "Aldeguer", "FA54", 54, "Spanish", "ES", 230)]),
    ("vr46", "Pertamina Enduro VR46 Racing Team", "VR46", "Ducati", "#FFE600", "#1A1A1A", False, [("Fabio", "Di Giannantonio", "FD49", 49, "Italian", "IT", 210), ("Franco", "Morbidelli", "FM21", 21, "Italian", "IT", 300)]),
    ("aprilia", "Aprilia Racing", "Aprilia", "Aprilia", "#B01E3C", "#7B2CBF", True, [("Marco", "Bezzecchi", "MB72", 72, "Italian", "IT", 110), ("Jorge", "Martín", "JM89", 89, "Spanish", "ES", 200)]),
    ("trackhouse", "Trackhouse MotoGP Team", "Trackhouse", "Aprilia", "#4D7CFE", "#F2A900", False, [("Ai", "Ogura", "AO79", 79, "Japanese", "JP", 330), ("Raúl", "Fernández", "RF25", 25, "Spanish", "ES", 360)]),
    ("ktm", "Red Bull KTM Factory Racing", "KTM", "KTM", "#FF6600", "#1B2A4A", True, [("Pedro", "Acosta", "PA37", 37, "Spanish", "ES", 150), ("Brad", "Binder", "BB33", 33, "South African", "ZA", 320)]),
    ("tech3", "Red Bull KTM Tech3", "Tech3", "KTM", "#3E63DD", "#FF6600", False, [("Enea", "Bastianini", "EB23", 23, "Italian", "IT", 310), ("Maverick", "Viñales", "MV12", 12, "Spanish", "ES", 340)]),
    ("yamaha", "Monster Energy Yamaha MotoGP", "Yamaha", "Yamaha", "#1E5BC6", "#0B0B0F", True, [("Fabio", "Quartararo", "FQ20", 20, "French", "FR", 260), ("Álex", "Rins", "AR42", 42, "Spanish", "ES", 470)]),
    ("pramac", "Prima Pramac Yamaha MotoGP", "Pramac", "Yamaha", "#8E4FC9", "#1E5BC6", False, [("Jack", "Miller", "JM43", 43, "Australian", "AU", 420), ("Toprak", "Razgatlıoğlu", "TR7", 7, "Turkish", "TR", 450)]),
    ("honda-hrc", "Honda HRC Castrol", "Honda HRC", "Honda", "#E4002B", "#F2F2F2", True, [("Joan", "Mir", "JM36", 36, "Spanish", "ES", 350), ("Luca", "Marini", "LM10", 10, "Italian", "IT", 400)]),
    ("lcr", "LCR Honda", "LCR", "Honda", "#00A0E0", "#E4002B", False, [("Johann", "Zarco", "JZ5", 5, "French", "FR", 380), ("Diogo", "Moreira", "DM11", 11, "Brazilian", "BR", 520)]),
]

# Moto2 / Moto3 use fictional demo teams & riders (real line-ups come from Phase 3).
_FIRST = ["Luca", "Mateo", "Kaito", "Adrián", "Noah", "Tomás", "Iván", "Rafael", "Jonas", "Elia", "Hugo", "Senna", "Daniel", "Filip", "Marco", "Nico", "Pablo", "Ryo", "Léo", "Andrea", "Samuel", "Bruno", "Oskar", "Emil", "Theo", "Dani", "Riccardo", "Joel"]
_LAST = ["Vidal", "Okada", "Ferretti", "Lindqvist", "Morales", "Brandt", "Castell", "Ruiz", "Hayashi", "Conti", "Lambert", "Navarro", "Kovač", "Duarte", "Sato", "Romano", "Esteve", "Dalton", "Ibáñez", "Mertens", "Galli", "Herrera", "Novak", "Silva", "Kimura", "Bianchi", "Ortega", "Rossetti"]
LOWER_CLASS_TEAMS = {
    "Moto2": [("apex-m2", "Apex Racing Moto2", "Apex", "Kalex", "#F2A900", "#1A1A1A"), ("vento-m2", "Vento Moto2 Team", "Vento", "Boscoscuro", "#00B3A4", "#FFFFFF"), ("corsa-m2", "Corsa Rossa Moto2", "Corsa Rossa", "Kalex", "#E23D28", "#FFFFFF"), ("blu-m2", "Blu Orizzonte Racing", "Blu Orizzonte", "Kalex", "#3A7BD5", "#FFFFFF"), ("nord-m2", "Nordlicht GP", "Nordlicht", "Forward", "#9BE15D", "#0B0B0F"), ("sakura-m2", "Sakura Speed Moto2", "Sakura Speed", "Kalex", "#FF7EB6", "#1A1A1A"), ("iberia-m2", "Iberia Junior Team", "Iberia JT", "Boscoscuro", "#C9A227", "#1A1A1A")],
    "Moto3": [("apex-m3", "Apex Racing Moto3", "Apex", "KTM", "#F2A900", "#1A1A1A"), ("vento-m3", "Vento Moto3 Team", "Vento", "Honda", "#00B3A4", "#FFFFFF"), ("corsa-m3", "Corsa Rossa Moto3", "Corsa Rossa", "Honda", "#E23D28", "#FFFFFF"), ("talenti-m3", "Talenti Racing", "Talenti", "KTM", "#7C5CFF", "#FFFFFF"), ("nord-m3", "Nordlicht Junior", "Nordlicht", "Husqvarna", "#9BE15D", "#0B0B0F"), ("sakura-m3", "Sakura Speed Moto3", "Sakura Speed", "Honda", "#FF7EB6", "#1A1A1A"), ("pampa-m3", "Pampa Moto Team", "Pampa", "Gas Gas", "#5BC0EB", "#1A1A1A")],
}

F1_POINTS = {"RACE": [25, 18, 15, 12, 10, 8, 6, 4, 2, 1], "SPRINT": [8, 7, 6, 5, 4, 3, 2, 1]}
MOTOGP_POINTS = {"RACE": [25, 20, 16, 13, 11, 10, 9, 8, 7, 6, 5, 4, 3, 2, 1], "SPRINT": [12, 9, 7, 6, 5, 4, 3, 2, 1]}

# (day offset from Friday, local HH:MM, minutes, type, name, short)
F1_CONVENTIONAL = [(0, "13:30", 60, SessionType.PRACTICE, "Practice 1", "FP1"), (0, "17:00", 60, SessionType.PRACTICE, "Practice 2", "FP2"), (1, "12:30", 60, SessionType.PRACTICE, "Practice 3", "FP3"), (1, "16:00", 60, SessionType.QUALIFYING, "Qualifying", "Q"), (2, "15:00", 120, SessionType.RACE, "Grand Prix", "RACE")]
F1_SPRINT = [(0, "12:30", 60, SessionType.PRACTICE, "Practice 1", "FP1"), (0, "16:30", 45, SessionType.SPRINT_QUALIFYING, "Sprint Qualifying", "SQ"), (1, "12:00", 60, SessionType.SPRINT, "Sprint", "SPR"), (1, "16:00", 60, SessionType.QUALIFYING, "Qualifying", "Q"), (2, "15:00", 120, SessionType.RACE, "Grand Prix", "RACE")]
MOTOGP_WEEKEND = {
    "Moto3": [(0, "09:00", 35, SessionType.PRACTICE, "Free Practice 1", "FP1"), (0, "13:15", 35, SessionType.PRACTICE, "Practice", "PR"), (1, "08:40", 30, SessionType.PRACTICE, "Free Practice 2", "FP2"), (1, "12:50", 40, SessionType.QUALIFYING, "Qualifying", "Q"), (2, "11:00", 40, SessionType.RACE, "Race", "RACE")],
    "Moto2": [(0, "09:50", 40, SessionType.PRACTICE, "Free Practice 1", "FP1"), (0, "14:05", 40, SessionType.PRACTICE, "Practice", "PR"), (1, "09:25", 30, SessionType.PRACTICE, "Free Practice 2", "FP2"), (1, "13:45", 40, SessionType.QUALIFYING, "Qualifying", "Q"), (2, "12:15", 40, SessionType.RACE, "Race", "RACE")],
    "MotoGP": [(0, "10:45", 45, SessionType.PRACTICE, "Free Practice 1", "FP1"), (0, "15:00", 60, SessionType.PRACTICE, "Practice", "PR"), (1, "10:10", 30, SessionType.PRACTICE, "Free Practice 2", "FP2"), (1, "10:50", 40, SessionType.QUALIFYING, "Qualifying", "Q"), (1, "15:00", 30, SessionType.SPRINT, "Tissot Sprint", "SPR"), (2, "09:40", 10, SessionType.WARMUP, "Warm Up", "WUP"), (2, "14:00", 45, SessionType.RACE, "Grand Prix", "RACE")],
}


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def text_on(hex_color: str) -> str:
    r, g, b = (int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return "#0B0B0F" if lum > 0.55 else "#FFFFFF"


def slugify(s: str) -> str:
    import unicodedata

    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return "-".join("".join(c if c.isalnum() else " " for c in s.lower()).split())


def upcoming_friday(today: date, min_days: int = 1) -> date:
    d = today + timedelta(days=min_days)
    while d.weekday() != 4:
        d += timedelta(days=1)
    return d


def local_to_utc(day: date, hhmm: str, tz: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    local = datetime.combine(day, time(h, m), tzinfo=ZoneInfo(tz))
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def weather(rng: random.Random, lat: float, forecast: bool) -> dict:
    base = 30 - abs(lat) * 0.35 + rng.uniform(-4, 4)
    wet = rng.random() < 0.08
    rain = rng.choice([0, 0, 5, 10, 20, 40]) if not wet else rng.choice([60, 80, 90])
    air = round(base - (3 if wet else 0), 1)
    return {
        "air_temp_c": air,
        "track_temp_c": round(air + (4 if wet else rng.uniform(8, 18)), 1),
        "humidity_pct": round(rng.uniform(35, 85 if not wet else 98)),
        "wind_kph": round(rng.uniform(3, 22), 1),
        "rain_chance_pct": rain,
        "is_wet": wet and not forecast,
        "weather_summary": "Wet" if (wet and not forecast) else ("Showers" if rain >= 40 else ("Cloudy" if rain >= 10 else "Sunny")),
    }


# --------------------------------------------------------------------------- #
# Simulation
# --------------------------------------------------------------------------- #
class Sim:
    def __init__(self, db, rng: random.Random):
        self.db = db
        self.rng = rng
        self.lap_rows: list[dict] = []
        self.stint_rows: list[dict] = []

    def timed_session(self, sess: Session, entries, base_ms: int, spread: float, push: float):
        """Practice/quali: best-lap classification only."""
        rows = []
        for e in entries:
            best = int(base_ms * push + e["pace"] * spread + self.rng.gauss(0, 180 if push < 1 else 380))
            rows.append((best, e))
        rows.sort(key=lambda r: r[0])
        p1 = rows[0][0]
        for pos, (best, e) in enumerate(rows, 1):
            meta = {}
            if sess.type == SessionType.QUALIFYING and sess.category == "F1":
                meta = {"q1_ms": best + 900, "q2_ms": best + 400 if pos <= 15 else None, "q3_ms": best if pos <= 10 else None}
            self.db.add(Result(session_id=sess.id, competitor_id=e["cid"], team_id=e["tid"], position=pos, sort_order=pos,
                               best_lap_ms=best, gap_to_leader_ms=best - p1, laps_completed=self.rng.randint(8, 26), meta=meta))
        return [e for _, e in rows]

    def race(self, sess: Session, grid: list[dict], base_ms: int, laps: int, points: list[int], is_f1: bool):
        rng = self.rng
        dnf_p = (0.045 if is_f1 else 0.07) * (0.5 if sess.type == SessionType.SPRINT else 1)
        cum: dict[int, list[int]] = {}
        lap_times: dict[int, list[int]] = {}
        compounds: dict[int, list[str | None]] = {}
        pit_laps: dict[int, set[int]] = {}
        for gpos, e in enumerate(grid, 1):
            form = rng.gauss(0, 220)
            stop_at = rng.randint(2, laps) if rng.random() < dnf_p else None
            plan: list[tuple[str, int]] = []
            if is_f1 and sess.type == SessionType.RACE:
                if rng.random() < 0.65:
                    s1 = rng.randint(int(laps * 0.35), int(laps * 0.55))
                    plan = [("MEDIUM", 1), ("HARD", s1 + 1)]
                else:
                    s1, s2 = rng.randint(int(laps * 0.25), int(laps * 0.35)), rng.randint(int(laps * 0.6), int(laps * 0.72))
                    plan = [("SOFT", 1), ("HARD", s1 + 1), ("MEDIUM", s2 + 1)]
            elif is_f1:
                plan = [("MEDIUM", 1)]
            else:
                plan = [(rng.choice(["MEDIUM", "SOFT"]), 1)]
            pits = {start - 1 for _, start in plan[1:]}
            t, total, comps = [], 0, []
            stint_idx, stint_start = 0, 1
            for n in range(1, laps + 1):
                if stop_at and n > stop_at:
                    break
                if stint_idx + 1 < len(plan) and n == plan[stint_idx + 1][1]:
                    stint_idx, stint_start = stint_idx + 1, n
                comp = plan[stint_idx][0]
                age = n - stint_start
                deg = {"SOFT": 75, "MEDIUM": 48, "HARD": 32}[comp] if is_f1 else 30
                comp_delta = {"SOFT": -450, "MEDIUM": 0, "HARD": 380}[comp] if is_f1 else 0
                fuel = (laps - n) * (55 if is_f1 else 20)
                lt = base_ms + e["pace"] + form + fuel + age * deg + comp_delta + rng.gauss(0, 260)
                if n == 1:
                    lt += 2600 + gpos * 230
                if n in pits:
                    lt += rng.gauss(21500, 900)
                if n - 1 in pits:
                    lt += 1800
                lt = int(lt)
                t.append(lt)
                comps.append(comp)
                total += lt
            cum[e["cid"]] = list(_accumulate(t))
            lap_times[e["cid"]] = t
            compounds[e["cid"]] = comps
            pit_laps[e["cid"]] = pits
            e["_stop"] = stop_at
            e["_plan"] = plan

        finishers = [e for e in grid if not e["_stop"]]
        leader = min(finishers, key=lambda e: cum[e["cid"]][-1])
        t_lead = cum[leader["cid"]][-1]
        out = []
        for e in grid:
            c = cum[e["cid"]]
            if e["_stop"]:
                out.append((1, -len(c), c[-1] if c else 0, e, len(c)))
                continue
            done = min(laps, sum(1 for x in c if x <= t_lead) + 1)
            out.append((0, -done, c[done - 1], e, done))
        out.sort(key=lambda r: (r[0], r[1], r[2]))

        # Truncate lapped runners' laps to what they completed
        for _, _, _, e, done in out:
            lap_times[e["cid"]] = lap_times[e["cid"]][:done]
            cum[e["cid"]] = cum[e["cid"]][:done]

        fastest = min(((min(lap_times[e["cid"]][1:] or [10**9]), e["cid"]) for e in grid))
        for pos, (dnf, _, total_ms, e, done) in enumerate(out, 1):
            lt = lap_times[e["cid"]]
            best = min(lt[1:] or lt or [None]) if lt else None
            classified = not dnf
            self.db.add(Result(
                session_id=sess.id, competitor_id=e["cid"], team_id=e["tid"],
                position=pos if classified else None, sort_order=pos,
                status=ResultStatus.FINISHED if classified else ResultStatus.DNF,
                status_detail=None if classified else rng.choice(["Collision", "Crash", "Technical", "Power unit" if is_f1 else "Mechanical"]),
                grid=grid.index(e) + 1, laps_completed=done,
                total_time_ms=total_ms if classified else None,
                gap_to_leader_ms=(total_ms - t_lead) if classified and done == laps else None,
                laps_behind=(laps - done) if classified else 0,
                best_lap_ms=best, best_lap_number=(lt.index(best) + 1) if best else None,
                is_fastest_lap=(e["cid"] == fastest[1]),
                pit_stops=len([p for p in pit_laps[e["cid"]] if p <= done]) if is_f1 else None,
                points=(points[pos - 1] if classified and pos <= len(points) else 0),
                top_speed_kph=round(rng.uniform(310, 345) if is_f1 else rng.uniform(320, 362), 1),
            ))
            # stints
            for i, (comp, start) in enumerate(e["_plan"], 1):
                if start > done:
                    break
                end = (e["_plan"][i][1] - 1) if i < len(e["_plan"]) else done
                self.stint_rows.append(dict(session_id=sess.id, competitor_id=e["cid"], stint_number=i, compound=comp,
                                            lap_start=start, lap_end=min(end, done), tyre_age_at_start=0 if i > 1 else rng.choice([0, 0, 3])))

        # Laps with running position
        alive = {e["cid"]: cum[e["cid"]] for e in grid}
        for n in range(1, laps + 1):
            running = sorted((c[n - 1], cid) for cid, c in alive.items() if len(c) >= n)
            for p, (_, cid) in enumerate(running, 1):
                lt = lap_times[cid][n - 1]
                self.lap_rows.append(dict(
                    session_id=sess.id, competitor_id=cid, lap_number=n, lap_time_ms=lt, position=p,
                    sector1_ms=int(lt * 0.31), sector2_ms=int(lt * 0.36), sector3_ms=lt - int(lt * 0.31) - int(lt * 0.36),
                    compound=compounds[cid][n - 1], is_pit_in=n in pit_laps[cid], is_pit_out=(n - 1) in pit_laps[cid],
                    is_personal_best=False, is_deleted=False, meta={},
                ))
        return out

    def flush(self):
        if self.lap_rows:
            self.db.execute(insert(Lap), self.lap_rows)
        if self.stint_rows:
            self.db.execute(insert(Stint), self.stint_rows)
        self.lap_rows, self.stint_rows = [], []


def _accumulate(xs):
    s = 0
    for x in xs:
        s += x
        yield s


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #
def get_circuit(db, cache, row) -> Circuit:
    slug = row[0]
    if slug in cache:
        return cache[slug]
    existing = db.query(Circuit).filter_by(slug=slug).one_or_none()
    if existing:
        cache[slug] = existing
        return existing
    c = Circuit(slug=slug, name=row[1], short_name=row[2], locality=row[2], country=row[3], country_code=row[4],
                latitude=row[5], longitude=row[6], timezone=row[7], length_km=row[8], turns=row[9], meta={"demo": True})
    db.add(c)
    db.flush()
    cache[slug] = c
    return c


def make_calendar_dates(n_rounds: int, next_round: int, next_friday: date) -> list[date]:
    gaps = [7 if (i % 3) else 14 for i in range(n_rounds)]
    fridays = [None] * n_rounds
    fridays[next_round - 1] = next_friday
    for r in range(next_round - 2, -1, -1):
        fridays[r] = fridays[r + 1] - timedelta(days=gaps[r])
    for r in range(next_round, n_rounds):
        fridays[r] = fridays[r - 1] + timedelta(days=gaps[r])
    return fridays


def build_teams(db, season, series, category, team_defs, rng) -> list[dict]:
    entries = []
    for slug, name, short, manu, c1, c2, factory, riders in team_defs:
        t = Team(season_id=season.id, category=category, slug=slug, name=name, short_name=short, manufacturer=manu,
                 primary_color=c1, secondary_color=c2, text_on_primary=text_on(c1), is_factory=factory)
        db.add(t)
        db.flush()
        for first, last, code, num, nat, cc, pace in riders:
            cslug = slugify(f"{first} {last}")
            comp = Competitor(series_id=series.id, slug=cslug, first_name=first, last_name=last, code=code, nationality=nat, country_code=cc)
            db.add(comp)
            db.flush()
            db.add(SeasonEntry(season_id=season.id, competitor_id=comp.id, team_id=t.id, category=category, number=num))
            entries.append({"cid": comp.id, "tid": t.id, "pace": pace, "num": num})
    return entries


def lower_class_defs(category: str, rng: random.Random):
    names = list(zip(rng.sample(_FIRST, 14), rng.sample(_LAST, 14)))
    defs = []
    for i, (slug, name, short, manu, c1, c2) in enumerate(LOWER_CLASS_TEAMS[category]):
        riders = []
        for j in range(2):
            first, last = names[i * 2 + j]
            num = rng.randint(2, 99)
            riders.append((first, last, f"{first[0]}{last[0]}{num}", num, "—", None, rng.randint(0, 900)))
        defs.append((slug, name, short, manu, c1, c2, False, riders))
    return defs


def add_sessions(db, ev, circuit, friday, category, template, now, rng):
    out = []
    for day, hhmm, mins, stype, name, short in template:
        start = local_to_utc(friday + timedelta(days=day), hhmm, circuit.timezone)
        end = start + timedelta(minutes=mins)
        finished = end < now
        s = Session(event_id=ev.id, category=category, type=stype, name=name, short_name=short, start_utc=start, end_utc=end,
                    status=SessionStatus.FINISHED if finished else SessionStatus.SCHEDULED, **weather(rng, circuit.latitude, not finished))
        db.add(s)
        out.append(s)
    db.flush()
    return out



def seed_f1(db, now: datetime, rng: random.Random, circuits: dict):
    year = now.year
    series = Series(slug="f1", name="Formula 1", short_name="F1", categories=["F1"], competitor_label="Driver",
                    team_label="Constructor", primary_color="#E10600")
    db.add(series)
    db.flush()
    season = Season(series_id=series.id, year=year, is_current=True, total_rounds=len(F1_CALENDAR), points_system=F1_POINTS, meta={"demo": True})
    db.add(season)
    db.flush()
    entries = build_teams(db, season, series, "F1", F1_TEAMS, rng)
    fridays = make_calendar_dates(len(F1_CALENDAR), len(F1_CALENDAR), upcoming_friday(now.date()))
    sim = Sim(db, rng)
    events = []
    for rnd, (row, fri) in enumerate(zip(F1_CALENDAR, fridays), 1):
        circuit = get_circuit(db, circuits, row)
        is_sprint = row[10]
        ev = Event(season_id=season.id, circuit_id=circuit.id, round=rnd, slug=slugify(row[11]), name=row[11],
                   start_date=fri, end_date=fri + timedelta(days=2), is_sprint_weekend=is_sprint)
        db.add(ev)
        db.flush()
        sessions = add_sessions(db, ev, circuit, fri, "F1", F1_SPRINT if is_sprint else F1_CONVENTIONAL, now, rng)
        speed = 160 if row[0] == "monaco" else rng.uniform(195, 235)
        base = int(circuit.length_km / speed * 3_600_000)
        race_laps = min(78, int(305 / circuit.length_km) + 1)
        grids = {}
        for s in sessions:
            if s.status != SessionStatus.FINISHED:
                continue
            if s.type == SessionType.PRACTICE:
                sim.timed_session(s, entries, base, 1.0, 1.0)
            elif s.type in (SessionType.QUALIFYING, SessionType.SPRINT_QUALIFYING):
                grids[s.type] = sim.timed_session(s, entries, base, 0.9, 0.975)
            elif s.type == SessionType.SPRINT:
                s.scheduled_laps = s.completed_laps = max(15, int(100 / circuit.length_km) + 1)
                sim.race(s, grids[SessionType.SPRINT_QUALIFYING], base, s.scheduled_laps, F1_POINTS["SPRINT"], True)
            elif s.type == SessionType.RACE:
                s.scheduled_laps = s.completed_laps = race_laps
                sim.race(s, grids[SessionType.QUALIFYING], base, race_laps, F1_POINTS["RACE"], True)
        for s in sessions:
            if s.type == SessionType.RACE and s.status != SessionStatus.FINISHED:
                s.scheduled_laps = race_laps
        ev.status = EventStatus.COMPLETED if all(s.status == SessionStatus.FINISHED for s in sessions) else EventStatus.SCHEDULED
        sim.flush()
        events.append(ev)
    db.flush()
    for ev in events:
        db.refresh(ev)
    compute_standings(db, season, "F1", events)


def seed_motogp(db, now: datetime, rng: random.Random, circuits: dict):
    year = now.year
    series = Series(slug="motogp", name="MotoGP", short_name="MotoGP", categories=["MotoGP", "Moto2", "Moto3"],
                    competitor_label="Rider", team_label="Team", primary_color="#C8102E")
    db.add(series)
    db.flush()
    season = Season(series_id=series.id, year=year, is_current=True, total_rounds=len(MOTOGP_CALENDAR),
                    points_system=MOTOGP_POINTS, meta={"demo": True})
    db.add(season)
    db.flush()
    class_entries = {
        "MotoGP": build_teams(db, season, series, "MotoGP", MOTOGP_TEAMS, rng),
        "Moto2": build_teams(db, season, series, "Moto2", lower_class_defs("Moto2", rng), rng),
        "Moto3": build_teams(db, season, series, "Moto3", lower_class_defs("Moto3", rng), rng),
    }
    fridays = make_calendar_dates(len(MOTOGP_CALENDAR), len(MOTOGP_CALENDAR), upcoming_friday(now.date(), 8))
    sim = Sim(db, rng)
    events = []
    class_factor = {"MotoGP": (1.0, 1.0), "Moto2": (1.045, 0.82), "Moto3": (1.10, 0.72)}  # lap time, race distance
    for rnd, (row, fri) in enumerate(zip(MOTOGP_CALENDAR, fridays), 1):
        circuit = get_circuit(db, circuits, row)
        ev = Event(season_id=season.id, circuit_id=circuit.id, round=rnd, slug=slugify(row[10]), name=row[10],
                   start_date=fri, end_date=fri + timedelta(days=2), is_sprint_weekend=True)
        db.add(ev)
        db.flush()
        all_sessions = []
        speed = rng.uniform(158, 182)
        for cat, template in MOTOGP_WEEKEND.items():
            sessions = add_sessions(db, ev, circuit, fri, cat, template, now, rng)
            all_sessions += sessions
            lap_f, dist_f = class_factor[cat]
            base = int(circuit.length_km / speed * 3_600_000 * lap_f)
            race_laps = max(12, round(118 * dist_f / circuit.length_km))
            entries = class_entries[cat]
            grid = None
            for s in sessions:
                if s.type == SessionType.RACE:
                    s.scheduled_laps = race_laps
                if s.type == SessionType.SPRINT:
                    s.scheduled_laps = race_laps // 2
                if s.status != SessionStatus.FINISHED:
                    continue
                if s.type in (SessionType.PRACTICE, SessionType.WARMUP):
                    sim.timed_session(s, entries, base, 1.0, 1.0)
                elif s.type == SessionType.QUALIFYING:
                    grid = sim.timed_session(s, entries, base, 0.9, 0.985)
                elif s.type == SessionType.SPRINT:
                    s.completed_laps = s.scheduled_laps
                    sim.race(s, grid, base, s.scheduled_laps, MOTOGP_POINTS["SPRINT"], False)
                elif s.type == SessionType.RACE:
                    s.completed_laps = race_laps
                    sim.race(s, grid, base, race_laps, MOTOGP_POINTS["RACE"], False)
        ev.status = EventStatus.COMPLETED if all(s.status == SessionStatus.FINISHED for s in all_sessions) else EventStatus.SCHEDULED
        sim.flush()
        events.append(ev)
    db.flush()
    for ev in events:
        db.refresh(ev)
    for cat in ("MotoGP", "Moto2", "Moto3"):
        compute_standings(db, season, cat, events)


def seed(now: datetime | None = None, series: list[str] | None = None, force: bool = False) -> list[str]:
    """Seed demo data. By default only series that are missing or already demo are (re)built,
    so real ingested data (fetch_f1 / fetch_motogp) is never overwritten unless force=True."""
    from sqlalchemy import select

    from scripts.common import delete_series, is_demo_series

    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    init_db()
    done = []
    with SessionLocal() as db:
        wanted = series or ["f1", "motogp"]
        for slug in wanted:
            exists = db.scalar(select(Series.id).where(Series.slug == slug)) is not None
            if exists and not is_demo_series(db, slug) and not force:
                print(f"  skip {slug}: holds real data (use --force to replace with demo)")
                continue
            delete_series(db, slug)
            circuits = {c.slug: c for c in db.scalars(select(Circuit))}
            (seed_f1 if slug == "f1" else seed_motogp)(db, now, random.Random(2026 if slug == "f1" else 4693), circuits)
            done.append(slug)
        db.commit()
    return done


if __name__ == "__main__":
    import argparse
    import time as _t

    ap = argparse.ArgumentParser(description="Seed a simulated season (demo data).")
    ap.add_argument("--series", choices=["f1", "motogp"], action="append", help="default: both")
    ap.add_argument("--force", action="store_true", help="also replace series that hold real data")
    a = ap.parse_args()
    t0 = _t.perf_counter()
    done = seed(series=a.series, force=a.force)
    print(f"Demo data seeded for {done or 'nothing'} in {_t.perf_counter() - t0:.1f}s")
