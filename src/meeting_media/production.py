"""Gunicorn factory. Startup must never initialize or migrate the writer's state."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .api import application
from .config import Settings
from .store import SCHEMA_VERSION


def create_app():
    settings = Settings.read(Path("config/production.toml"))
    if settings.environment != "production":
        raise RuntimeError("expected production configuration")
    token = os.environ.get("TRANSCRIPT_API_TOKEN", "")
    if not token.isascii() or not token.isprintable() or " " in token or not token:
        raise RuntimeError("invalid TRANSCRIPT_API_TOKEN")
    path = settings.root / "media.sqlite"
    if not path.is_file():
        raise RuntimeError("production database missing")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION:
            raise RuntimeError("incompatible production schema")
        db.execute("SELECT key FROM meetings LIMIT 0")
    return application(settings, token)
