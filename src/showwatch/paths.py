"""Filesystem locations. Everything mutable lives under ./data (gitignored)."""
from __future__ import annotations

import os
from pathlib import Path

_DEFAULT_ROOT = Path(__file__).resolve().parents[2]
ROOT = Path(os.environ.get("SHOWWATCH_HOME", str(_DEFAULT_ROOT)))
DATA = ROOT / "data"
PROFILE_DIR = DATA / "profile"
DB_PATH = DATA / "showwatch.db"
LOG_DIR = DATA / "logs"
DUMP_DIR = DATA / "dumps"
STOP_FILE = DATA / "STOP"


def ensure_dirs() -> None:
    for d in (DATA, PROFILE_DIR, LOG_DIR, DUMP_DIR):
        d.mkdir(parents=True, exist_ok=True)
