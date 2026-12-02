"""Write the deployable snapshot: data/paddock.db -> data/deploy.db (compacted, single file, no WAL).

The live site (Vercel) opens deploy.db read-only. Run this after the fetch scripts, then commit deploy.db:

    python -m scripts.export_db
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data"


def export(src: Path = DATA / "paddock.db", dst: Path = DATA / "deploy.db") -> int:
    if not src.exists():
        sys.exit(f"{src} not found: run the fetch scripts first")
    tmp = dst.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    con = sqlite3.connect(src)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.execute("VACUUM INTO ?", (str(tmp),))
    finally:
        con.close()
    out = sqlite3.connect(tmp)
    try:
        out.execute("PRAGMA journal_mode=DELETE")  # a plain file that opens read-only anywhere
        (bad,) = out.execute("PRAGMA integrity_check").fetchone()
        if bad != "ok":
            sys.exit(f"integrity check failed: {bad}")
    finally:
        out.close()
    tmp.replace(dst)
    return dst.stat().st_size


if __name__ == "__main__":
    size = export()
    print(f"Wrote {DATA / 'deploy.db'} ({size / 1e6:.1f} MB)")
