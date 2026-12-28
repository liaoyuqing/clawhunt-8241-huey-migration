"""Runtime configuration (v1 baseline: SQLite only).

Environment variables:
- MEMBERHUB_DB_URL: SQLAlchemy URL of the SQLite database.
  Default: <app-root>/data/memberhub.db
"""
from __future__ import annotations

import os
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = APP_ROOT / "data"


def sqlite_db_url() -> str:
    raw = os.environ.get("MEMBERHUB_DB_URL")
    if raw:
        return raw
    return "sqlite:///" + str(DATA_DIR / "memberhub.db").replace("\\", "/")
