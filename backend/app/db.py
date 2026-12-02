from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from .models import Base

BACKEND_DIR = Path(__file__).resolve().parent.parent

# Read-only mode serves the committed snapshot (data/deploy.db) without ever writing to it.
# It is on automatically on Vercel, whose file system is read-only; set PADDOCK_READONLY=1 to try it locally.
READ_ONLY = bool(os.environ.get("PADDOCK_READONLY") or os.environ.get("VERCEL"))
DEFAULT_DB = BACKEND_DIR / "data" / ("deploy.db" if READ_ONLY else "paddock.db")
DB_PATH = Path(os.environ.get("PADDOCK_DB", DEFAULT_DB))

if READ_ONLY:
    # immutable=1: no locks, no -wal/-shm files, nothing written next to the database
    engine = create_engine(f"sqlite:///file:{DB_PATH.as_posix()}?mode=ro&immutable=1&uri=true",
                           connect_args={"check_same_thread": False})
else:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{DB_PATH}", connect_args={"check_same_thread": False})


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA foreign_keys=ON")
    if not READ_ONLY:
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
    cur.close()


SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db(drop: bool = False) -> None:
    if drop:
        Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
