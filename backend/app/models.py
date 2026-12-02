"""
Unified motorsport schema for Formula 1 and MotoGP (incl. Moto2 / Moto3).

Design rules
------------
* One schema, many series. Anything that only one series has goes into the
  ``meta`` JSON column of the row it belongs to (F1 Q1/Q2/Q3 times, DRS, MotoGP
  front/rear tyre, long-lap penalties, ...).
* ``category`` separates MotoGP classes (``MotoGP`` / ``Moto2`` / ``Moto3``).
  F1 rows use ``category = "F1"``. Events are shared by every class that races
  that weekend; sessions, teams, entries and standings are per category.
* All times are stored in UTC (naive ``datetime`` interpreted as UTC). Durations
  are integer milliseconds so they sort and diff exactly.
* Colors are ``#RRGGBB`` strings used directly by the UI theme engine.
"""

from __future__ import annotations

import enum
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    type_annotation_map = {dict: JSON, list: JSON}


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )


# --------------------------------------------------------------------------- #
# Enums
# --------------------------------------------------------------------------- #
class SessionType(str, enum.Enum):
    PRACTICE = "PRACTICE"          # F1 FP1-3, MotoGP FP1/FP2/P1/P2
    WARMUP = "WARMUP"              # MotoGP Sunday warm-up
    QUALIFYING = "QUALIFYING"      # F1 Q / MotoGP Q1+Q2 (parts in meta)
    SPRINT_QUALIFYING = "SPRINT_QUALIFYING"  # F1 sprint shootout
    SPRINT = "SPRINT"              # F1 sprint / MotoGP Tissot sprint
    RACE = "RACE"


class SessionStatus(str, enum.Enum):
    SCHEDULED = "SCHEDULED"
    LIVE = "LIVE"
    FINISHED = "FINISHED"
    CANCELLED = "CANCELLED"


class EventStatus(str, enum.Enum):
    SCHEDULED = "SCHEDULED"
    LIVE = "LIVE"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class ResultStatus(str, enum.Enum):
    FINISHED = "FINISHED"   # classified, on the lead lap or lapped
    DNF = "DNF"
    DNS = "DNS"
    DSQ = "DSQ"
    NC = "NC"               # not classified


class StandingKind(str, enum.Enum):
    COMPETITOR = "COMPETITOR"   # drivers' / riders' championship
    TEAM = "TEAM"               # constructors' / teams' championship


# --------------------------------------------------------------------------- #
# Reference data
# --------------------------------------------------------------------------- #
class Series(Base, TimestampMixin):
    """A championship family: ``f1`` or ``motogp``."""

    __tablename__ = "series"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(16), unique=True)        # f1, motogp
    name: Mapped[str] = mapped_column(String(64))                     # Formula 1
    short_name: Mapped[str] = mapped_column(String(16))               # F1
    categories: Mapped[list] = mapped_column(JSON, default=list)      # ["MotoGP","Moto2","Moto3"]
    competitor_label: Mapped[str] = mapped_column(String(16), default="Driver")  # Driver / Rider
    team_label: Mapped[str] = mapped_column(String(16), default="Team")         # Constructor / Team
    primary_color: Mapped[str] = mapped_column(String(7), default="#E10600")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)

    seasons: Mapped[list[Season]] = relationship(back_populates="series")


class Circuit(Base, TimestampMixin):
    __tablename__ = "circuits"

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    short_name: Mapped[str | None] = mapped_column(String(64))
    locality: Mapped[str | None] = mapped_column(String(64))
    country: Mapped[str | None] = mapped_column(String(64))
    country_code: Mapped[str | None] = mapped_column(String(3))       # ISO-3166 alpha-2/3
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    timezone: Mapped[str | None] = mapped_column(String(64))          # IANA, e.g. Asia/Dubai

    # Circuit stats (widget: "Circuit Info")
    length_km: Mapped[float | None] = mapped_column(Float)
    turns: Mapped[int | None] = mapped_column(Integer)
    left_turns: Mapped[int | None] = mapped_column(Integer)
    right_turns: Mapped[int | None] = mapped_column(Integer)
    longest_straight_m: Mapped[int | None] = mapped_column(Integer)
    elevation_change_m: Mapped[float | None] = mapped_column(Float)
    first_held: Mapped[int | None] = mapped_column(Integer)
    lap_record_ms: Mapped[int | None] = mapped_column(Integer)
    lap_record_holder: Mapped[str | None] = mapped_column(String(64))
    lap_record_year: Mapped[int | None] = mapped_column(Integer)

    # Normalised outline in a 0..1000 viewBox: [[x, y], ...] for the SVG map
    outline: Mapped[list | None] = mapped_column(JSON)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)  # F1 drs_zones, MotoGP width...


class Season(Base, TimestampMixin):
    __tablename__ = "seasons"
    __table_args__ = (UniqueConstraint("series_id", "year"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    year: Mapped[int] = mapped_column(Integer)
    is_current: Mapped[bool] = mapped_column(Boolean, default=False)
    total_rounds: Mapped[int | None] = mapped_column(Integer)
    points_system: Mapped[dict] = mapped_column(JSON, default=dict)  # {"RACE":[25,18,..],"SPRINT":[..]}
    meta: Mapped[dict] = mapped_column(JSON, default=dict)

    series: Mapped[Series] = relationship(back_populates="seasons")
    events: Mapped[list[Event]] = relationship(
        back_populates="season", order_by="Event.round"
    )
    teams: Mapped[list[Team]] = relationship(back_populates="season")


class Team(Base, TimestampMixin):
    """A team *for one season and category* (liveries and names change yearly)."""

    __tablename__ = "teams"
    __table_args__ = (UniqueConstraint("season_id", "category", "slug"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(16), index=True)    # F1 / MotoGP / Moto2 / Moto3
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(128))                   # Scuderia Ferrari HP
    short_name: Mapped[str] = mapped_column(String(32))              # Ferrari
    manufacturer: Mapped[str | None] = mapped_column(String(32))     # Ducati / Mercedes (PU)
    nationality: Mapped[str | None] = mapped_column(String(64))
    is_factory: Mapped[bool] = mapped_column(Boolean, default=False)

    # Theme engine
    primary_color: Mapped[str] = mapped_column(String(7), default="#888888")
    secondary_color: Mapped[str] = mapped_column(String(7), default="#FFFFFF")
    text_on_primary: Mapped[str] = mapped_column(String(7), default="#FFFFFF")
    logo_url: Mapped[str | None] = mapped_column(String(512))
    meta: Mapped[dict] = mapped_column(JSON, default=dict)

    season: Mapped[Season] = relationship(back_populates="teams")
    entries: Mapped[list[SeasonEntry]] = relationship(back_populates="team")


class Competitor(Base, TimestampMixin):
    """A driver or rider. Career-level: not tied to a season."""

    __tablename__ = "competitors"
    __table_args__ = (UniqueConstraint("series_id", "slug"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(64))
    first_name: Mapped[str] = mapped_column(String(64))
    last_name: Mapped[str] = mapped_column(String(64))
    code: Mapped[str | None] = mapped_column(String(4))              # VER / MM93
    nationality: Mapped[str | None] = mapped_column(String(64))
    country_code: Mapped[str | None] = mapped_column(String(3))
    date_of_birth: Mapped[date | None] = mapped_column(Date)
    headshot_url: Mapped[str | None] = mapped_column(String(512))
    external_ids: Mapped[dict] = mapped_column(JSON, default=dict)   # {"openf1": 1, "pulselive": "uuid"}
    meta: Mapped[dict] = mapped_column(JSON, default=dict)

    entries: Mapped[list[SeasonEntry]] = relationship(back_populates="competitor")

    @property
    def full_name(self) -> str:
        return f"{self.first_name} {self.last_name}"


class SeasonEntry(Base, TimestampMixin):
    """Entry list: which competitor drives for which team, with which number."""

    __tablename__ = "season_entries"
    __table_args__ = (UniqueConstraint("season_id", "competitor_id", "team_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"))
    competitor_id: Mapped[int] = mapped_column(ForeignKey("competitors.id", ondelete="CASCADE"))
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(16), index=True)
    number: Mapped[int | None] = mapped_column(Integer)
    is_full_time: Mapped[bool] = mapped_column(Boolean, default=True)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)

    competitor: Mapped[Competitor] = relationship(back_populates="entries")
    team: Mapped[Team] = relationship(back_populates="entries")


# --------------------------------------------------------------------------- #
# Calendar
# --------------------------------------------------------------------------- #
class Event(Base, TimestampMixin):
    """A race weekend (Grand Prix)."""

    __tablename__ = "events"
    __table_args__ = (UniqueConstraint("season_id", "round"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"))
    circuit_id: Mapped[int | None] = mapped_column(ForeignKey("circuits.id"))
    round: Mapped[int] = mapped_column(Integer)
    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(128))                  # Abu Dhabi Grand Prix
    official_name: Mapped[str | None] = mapped_column(String(256))
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    status: Mapped[EventStatus] = mapped_column(Enum(EventStatus), default=EventStatus.SCHEDULED)
    is_sprint_weekend: Mapped[bool] = mapped_column(Boolean, default=False)
    external_ids: Mapped[dict] = mapped_column(JSON, default=dict)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)

    season: Mapped[Season] = relationship(back_populates="events")
    circuit: Mapped[Circuit | None] = relationship()
    sessions: Mapped[list[Session]] = relationship(
        back_populates="event", order_by="Session.start_utc"
    )


class Session(Base, TimestampMixin):
    __tablename__ = "sessions"
    __table_args__ = (Index("ix_sessions_start", "start_utc"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(16), index=True)
    type: Mapped[SessionType] = mapped_column(Enum(SessionType))
    name: Mapped[str] = mapped_column(String(64))                   # "FP1", "Q2", "Tissot Sprint"
    short_name: Mapped[str] = mapped_column(String(16))             # "FP1", "SPR"
    start_utc: Mapped[datetime] = mapped_column(DateTime)
    end_utc: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[SessionStatus] = mapped_column(
        Enum(SessionStatus), default=SessionStatus.SCHEDULED
    )
    scheduled_laps: Mapped[int | None] = mapped_column(Integer)
    completed_laps: Mapped[int | None] = mapped_column(Integer)

    # Weather snapshot (widget: "Circuit Info & Weather")
    weather_summary: Mapped[str | None] = mapped_column(String(32))  # Sunny / Cloudy / Wet
    air_temp_c: Mapped[float | None] = mapped_column(Float)
    track_temp_c: Mapped[float | None] = mapped_column(Float)
    humidity_pct: Mapped[float | None] = mapped_column(Float)
    wind_kph: Mapped[float | None] = mapped_column(Float)
    rain_chance_pct: Mapped[float | None] = mapped_column(Float)
    is_wet: Mapped[bool] = mapped_column(Boolean, default=False)

    external_ids: Mapped[dict] = mapped_column(JSON, default=dict)  # {"openf1_session_key": 9999}
    meta: Mapped[dict] = mapped_column(JSON, default=dict)

    event: Mapped[Event] = relationship(back_populates="sessions")
    results: Mapped[list[Result]] = relationship(
        back_populates="session", order_by="Result.sort_order"
    )


# --------------------------------------------------------------------------- #
# Results & telemetry
# --------------------------------------------------------------------------- #
class Result(Base, TimestampMixin):
    """Classification row for one competitor in one session."""

    __tablename__ = "results"
    __table_args__ = (UniqueConstraint("session_id", "competitor_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    competitor_id: Mapped[int] = mapped_column(ForeignKey("competitors.id"), index=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))

    position: Mapped[int | None] = mapped_column(Integer)           # null when not classified
    sort_order: Mapped[int] = mapped_column(Integer)                # always set; DNFs sort last
    status: Mapped[ResultStatus] = mapped_column(Enum(ResultStatus), default=ResultStatus.FINISHED)
    status_detail: Mapped[str | None] = mapped_column(String(64))   # "Collision", "+1 Lap"
    grid: Mapped[int | None] = mapped_column(Integer)
    laps_completed: Mapped[int | None] = mapped_column(Integer)
    total_time_ms: Mapped[int | None] = mapped_column(Integer)
    gap_to_leader_ms: Mapped[int | None] = mapped_column(Integer)
    laps_behind: Mapped[int] = mapped_column(Integer, default=0)
    best_lap_ms: Mapped[int | None] = mapped_column(Integer)
    best_lap_number: Mapped[int | None] = mapped_column(Integer)
    is_fastest_lap: Mapped[bool] = mapped_column(Boolean, default=False)
    top_speed_kph: Mapped[float | None] = mapped_column(Float)
    pit_stops: Mapped[int | None] = mapped_column(Integer)
    points: Mapped[float] = mapped_column(Float, default=0)
    # F1: {"q1_ms":..,"q2_ms":..,"q3_ms":..}; MotoGP: {"q_part":"Q2","long_lap":1}
    meta: Mapped[dict] = mapped_column(JSON, default=dict)

    session: Mapped[Session] = relationship(back_populates="results")
    competitor: Mapped[Competitor] = relationship()
    team: Mapped[Team] = relationship()


class Lap(Base):
    """Lap-by-lap timing — source for pace charts."""

    __tablename__ = "laps"
    __table_args__ = (
        UniqueConstraint("session_id", "competitor_id", "lap_number"),
        Index("ix_laps_session_comp", "session_id", "competitor_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    competitor_id: Mapped[int] = mapped_column(ForeignKey("competitors.id"))
    lap_number: Mapped[int] = mapped_column(Integer)
    lap_time_ms: Mapped[int | None] = mapped_column(Integer)
    position: Mapped[int | None] = mapped_column(Integer)
    sector1_ms: Mapped[int | None] = mapped_column(Integer)
    sector2_ms: Mapped[int | None] = mapped_column(Integer)
    sector3_ms: Mapped[int | None] = mapped_column(Integer)
    sector4_ms: Mapped[int | None] = mapped_column(Integer)          # MotoGP has 4 sectors
    top_speed_kph: Mapped[float | None] = mapped_column(Float)
    compound: Mapped[str | None] = mapped_column(String(16))         # F1 SOFT/MEDIUM/HARD; MotoGP rear
    tyre_age_laps: Mapped[int | None] = mapped_column(Integer)
    is_pit_in: Mapped[bool] = mapped_column(Boolean, default=False)
    is_pit_out: Mapped[bool] = mapped_column(Boolean, default=False)
    is_personal_best: Mapped[bool] = mapped_column(Boolean, default=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, default=False)  # track limits
    meta: Mapped[dict] = mapped_column(JSON, default=dict)            # MotoGP {"front":"SOFT"}


class Stint(Base):
    """Tyre stints (F1 compounds, MotoGP front/rear in meta)."""

    __tablename__ = "stints"
    __table_args__ = (UniqueConstraint("session_id", "competitor_id", "stint_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"))
    competitor_id: Mapped[int] = mapped_column(ForeignKey("competitors.id"))
    stint_number: Mapped[int] = mapped_column(Integer)
    compound: Mapped[str | None] = mapped_column(String(16))
    lap_start: Mapped[int] = mapped_column(Integer)
    lap_end: Mapped[int | None] = mapped_column(Integer)
    tyre_age_at_start: Mapped[int] = mapped_column(Integer, default=0)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)


class Standing(Base, TimestampMixin):
    """Championship table *after* a given round — gives points-progression for free."""

    __tablename__ = "standings"
    __table_args__ = (
        Index("ix_standings_lookup", "season_id", "category", "kind", "round"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    season_id: Mapped[int] = mapped_column(ForeignKey("seasons.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(16))
    kind: Mapped[StandingKind] = mapped_column(Enum(StandingKind))
    round: Mapped[int] = mapped_column(Integer)
    event_id: Mapped[int | None] = mapped_column(ForeignKey("events.id"))
    competitor_id: Mapped[int | None] = mapped_column(ForeignKey("competitors.id"))
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"))
    position: Mapped[int] = mapped_column(Integer)
    points: Mapped[float] = mapped_column(Float, default=0)
    wins: Mapped[int] = mapped_column(Integer, default=0)
    podiums: Mapped[int] = mapped_column(Integer, default=0)
    poles: Mapped[int] = mapped_column(Integer, default=0)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)

    competitor: Mapped[Competitor | None] = relationship()
    team: Mapped[Team | None] = relationship()


# --------------------------------------------------------------------------- #
# Ingestion cache bookkeeping (strict caching: frontend never hits upstream)
# --------------------------------------------------------------------------- #
class SourceFetch(Base):
    __tablename__ = "source_fetches"
    __table_args__ = (UniqueConstraint("source", "resource_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(32))           # fastf1 / openf1 / pulselive / demo
    resource_key: Mapped[str] = mapped_column(String(256))    # e.g. "results:2026:24:R"
    fetched_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), default="ok")  # ok / error / fallback
    http_status: Mapped[int | None] = mapped_column(Integer)
    etag: Mapped[str | None] = mapped_column(String(128))
    error: Mapped[str | None] = mapped_column(String(512))
