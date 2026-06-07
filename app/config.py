"""Configuration: paths, constants, and environment overrides.

Paths and flags are read from the environment at call time (not import time)
so tests can point the app at a temporary data directory per test.
"""
from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Chunking
DEFAULT_WINDOW_SECONDS = 30
WINDOW_MIN_SECONDS = 5
WINDOW_MAX_SECONDS = 600
# A final chunk shorter than this fraction of the target window is merged
# into the previous chunk (single pass).
TAIL_MIN_FRACTION = 0.35

# Audio extraction
AUDIO_BITRATE = "96k"


def data_dir() -> Path:
    return Path(os.environ.get("VERBATIM_DATA_DIR") or PROJECT_ROOT / "data")


def db_path() -> Path:
    return data_dir() / "verbatim.db"


def jobs_dir() -> Path:
    return data_dir() / "jobs"


def job_dir(job_id: str) -> Path:
    return jobs_dir() / job_id


def fake_media() -> bool:
    """Use the fake (no-ffmpeg) media backend — set by the test suite."""
    return os.environ.get("VERBATIM_FAKE_MEDIA") == "1"


def sync_processing() -> bool:
    """Process jobs inline instead of in a background thread — set by tests."""
    return os.environ.get("VERBATIM_SYNC_PROCESSING") == "1"


def ffmpeg_override() -> str | None:
    return os.environ.get("VERBATIM_FFMPEG") or None


def ffprobe_override() -> str | None:
    return os.environ.get("VERBATIM_FFPROBE") or None
