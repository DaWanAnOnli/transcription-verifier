"""SQLite access: one connection per thread, WAL mode, schema migration.

SQLite connections must not be shared across threads; request handlers and
the background processing thread each get their own via ``threading.local()``.
Connections are keyed by database path so tests that switch
``VERBATIM_DATA_DIR`` between tests get a fresh connection automatically.
"""
from __future__ import annotations

import sqlite3
import threading

from . import config

_local = threading.local()

SCHEMA_V1 = """
CREATE TABLE jobs (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('processing', 'ready', 'error')),
  error TEXT,
  srt_filename TEXT NOT NULL,
  media_filename TEXT NOT NULL,
  media_path TEXT,
  audio_path TEXT,
  audio_mime TEXT,
  duration_ms INTEGER,
  timeline_ms INTEGER,
  window_ms INTEGER NOT NULL,
  cue_count INTEGER NOT NULL DEFAULT 0,
  chunk_count INTEGER NOT NULL DEFAULT 0,
  last_chunk_index INTEGER NOT NULL DEFAULT 0,
  warnings TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL
);

CREATE TABLE chunks (
  job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL,
  start_ms INTEGER NOT NULL,
  end_ms INTEGER NOT NULL,          -- exclusive
  finished INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (job_id, idx)
);

CREATE TABLE cues (
  job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  cue_index INTEGER NOT NULL,       -- 0-based position in the original file
  chunk_idx INTEGER NOT NULL DEFAULT -1,  -- assigned during processing
  start_ms INTEGER NOT NULL,        -- immutable
  end_ms INTEGER NOT NULL,          -- immutable
  srt_number INTEGER NOT NULL,      -- sequence number as written in the file
  original_text TEXT NOT NULL,      -- immutable baseline ("changed" compares against this)
  current_text TEXT NOT NULL,       -- last SAVED text (initialised to original_text)
  PRIMARY KEY (job_id, cue_index)
);
CREATE INDEX idx_cues_chunk ON cues(job_id, chunk_idx);

CREATE TABLE events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  chunk_idx INTEGER,                -- NULL for job-level events
  type TEXT NOT NULL,               -- job_created|job_ready|job_error|chunk_saved|finish_set|finish_unset|export
  ts TEXT NOT NULL,                 -- UTC ISO 8601
  payload TEXT                      -- JSON, shape depends on type
);
CREATE INDEX idx_events_job ON events(job_id, id);
CREATE INDEX idx_events_chunk ON events(job_id, chunk_idx, id);

PRAGMA user_version = 1;
"""


def get_conn() -> sqlite3.Connection:
    """Return this thread's connection to the current database path."""
    path = str(config.db_path())
    conn = getattr(_local, "conn", None)
    if conn is not None and getattr(_local, "path", None) == path:
        return conn
    if conn is not None:
        conn.close()
    config.data_dir().mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    _local.conn = conn
    _local.path = path
    return conn


def migrate() -> None:
    """Create/upgrade the schema (idempotent)."""
    conn = get_conn()
    (version,) = conn.execute("PRAGMA user_version").fetchone()
    if version < 1:
        conn.executescript(SCHEMA_V1)
        conn.commit()


def close_thread_conn() -> None:
    """Close this thread's connection (used by background threads on exit)."""
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None
        _local.path = None
