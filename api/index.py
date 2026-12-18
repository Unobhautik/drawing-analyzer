"""Vercel entry point: the whole FastAPI app runs as this one Python function.

See the "Hosted demo on Vercel" section of the README for what runs where.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.main import app  # noqa: E402,F401
