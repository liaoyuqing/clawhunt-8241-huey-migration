"""Runtime configuration for MemberHub v1/v2.

Environment variables:
- MEMBERHUB_DB_URL: SQLAlchemy URL of the SQLite database.
  Default: <app-root>/data/memberhub.db
- MEMBERHUB_PG_URL: SQLAlchemy URL of the PostgreSQL 16 database (v2).
- MEMBERHUB_STATE_FILE: backend state JSON (default <app-root>/data/backends.json).
- MEMBERHUB_SOURCE_DB: SQLite source used by the backfill CLI.
- MEMBERHUB_BACKFILL_REPORT: path of the backfill verification report.
"""
from __future__ import annotations

import os
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = APP_ROOT / "data"
DEFAULT_STATE_FILE = DATA_DIR / "backends.json"
DEFAULT_BACKFILL_REPORT = DATA_DIR / "backfill_report.json"


def _sqlite_path_from_url(raw: str) -> Path | None:
    prefix = "sqlite:///"
    if raw.startswith(prefix):
        return Path(raw[len(prefix):])
    return None


def sqlite_db_url() -> str:
    raw = os.environ.get("MEMBERHUB_DB_URL")
    if raw:
        return raw
    return "sqlite:///" + str(DATA_DIR / "memberhub.db").replace("\\", "/")


def sqlite_db_path() -> Path:
    raw = os.environ.get("MEMBERHUB_DB_URL")
    if raw:
        path = _sqlite_path_from_url(raw)
        if path is not None:
            return path
    return DATA_DIR / "memberhub.db"


def state_file_path() -> Path:
    raw = os.environ.get("MEMBERHUB_STATE_FILE")
    return Path(raw) if raw else DEFAULT_STATE_FILE


def source_db_path() -> Path:
    raw = os.environ.get("MEMBERHUB_SOURCE_DB")
    if raw:
        path = _sqlite_path_from_url(raw)
        return path if path is not None else Path(raw)
    return DATA_DIR / "memberhub.db"


def backfill_report_path() -> Path:
    raw = os.environ.get("MEMBERHUB_BACKFILL_REPORT")
    return Path(raw) if raw else DEFAULT_BACKFILL_REPORT


def pg_url() -> str | None:
    raw = os.environ.get("MEMBERHUB_PG_URL")
    if raw and raw.strip():
        return raw.strip()
    return None


def normalize_pg_url(url: str) -> str:
    """Accept postgres://, postgresql:// and postgresql+psycopg:// URLs."""
    url = (url or "").strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url
