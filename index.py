"""Vercel entry point: exposes the FastAPI app (backend/app/main.py).

Vercel's FastAPI support routes every request here; the app serves the pages, /api/*, /static/*
and /docs itself, reading the committed snapshot backend/data/deploy.db read-only.
Locally, run uvicorn from backend/ instead (see README).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "backend"))

from app.main import app  # noqa: E402,F401
