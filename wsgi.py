#!/usr/bin/env python
"""Environment-aware WSGI entry point for Gunicorn / Render / Railway.

Supports:
  - SQLite  (default, via .env or dev fallback)
  - PostgreSQL (when FPU_DATABASE_URL is set)
  - Docker + local + Render deployments

Run locally:
    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    gunicorn wsgi:app        # or just: python -m app

On Render / Railway / any Docker container:
    The Procfile uses `web: gunicorn wsgi:app -w 2 -b 0.0.0.0:$PORT`
"""
from dotenv import load_dotenv

load_dotenv()  # loads .env if present

from app import app  # noqa: E402, F401