"""Vercel entry point: exposes the FastAPI app (backend/app/main.py) as a Python serverless function.

vercel.json rewrites every path here; the app serves pages, /api/*, /static/* and /docs itself,
reading the committed snapshot backend/data/deploy.db read-only.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.main import app  # noqa: E402,F401
