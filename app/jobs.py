"""Service layer: job lifecycle, persistence, and the timestamped event log.

Invariants owned here:
- ``original.srt`` is written once with the exact uploaded bytes and never
  reopened for writing.
- The DB (``cues.current_text``) is the working copy; "changed" is always
  derived by comparing against the immutable ``original_text``.
- Every mutation that the product audits (save / finish toggle / export)
  writes exactly one timestamped event row.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from . import config, db, models, srt_utils
from .chunking import assign_cues_to_chunks, compute_chunks
from .errors import InvalidInput, JobBusy, JobNotFound
from .media import get_backend


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def add_event(
    conn: sqlite3.Connection,
    job_id: str,
    type_: str,
    chunk_idx: int | None = None,
    payload: Any = None,
) -> str:
    """Insert one timestamped event row (caller owns the transaction)."""
    ts = utc_now_iso()
    conn.execute(
        "INSERT INTO events (job_id, chunk_idx, type, ts, payload) VALUES (?, ?, ?, ?, ?)",
        (job_id, chunk_idx, type_, ts, json.dumps(payload) if payload is not None else None),
    )
    return ts


# ---------------------------------------------------------------- creation

_EXT_RE = re.compile(r"\.[a-z0-9]{1,8}$")


def _safe_media_ext(filename: str) -> str:
    ext = Path(filename or "").suffix.lower()
    return ext if _EXT_RE.fullmatch(ext) else ".bin"


def create_job(
    *,
    name: str,
    window_seconds: int,
    srt_filename: str,
    srt_data: bytes,
    media_filename: str,
    media_stream: BinaryIO,
) -> str:
    """Create a job: store files, insert rows, kick off processing.

    Raises BadSrt for unusable SRT input and InvalidInput for a bad window —
    both before anything is written to disk.
    """
    if not (config.WINDOW_MIN_SECONDS <= window_seconds <= config.WINDOW_MAX_SECONDS):
        raise InvalidInput(
            f"window_seconds must be between {config.WINDOW_MIN_SECONDS} and "
            f"{config.WINDOW_MAX_SECONDS}"
        )
    parsed = srt_utils.parse_srt_bytes(srt_data)  # raises BadSrt

    job_id = uuid.uuid4().hex
    job_path = config.job_dir(job_id)
    try:
        (job_path / "exports").mkdir(parents=True)
        # The exact uploaded bytes; never reopened for writing.
        (job_path / "original.srt").write_bytes(srt_data)
        media_path = job_path / f"media{_safe_media_ext(media_filename)}"
        with open(media_path, "wb") as out:
            shutil.copyfileobj(media_stream, out)

        conn = db.get_conn()
        with conn:
            conn.execute(
                "INSERT INTO jobs (id, name, status, srt_filename, media_filename,"
                " media_path, window_ms, cue_count, warnings, created_at)"
                " VALUES (?, ?, 'processing', ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    name,
                    srt_filename,
                    media_filename,
                    str(media_path),
                    window_seconds * 1000,
                    len(parsed.cues),
                    json.dumps(list(parsed.warnings)),
                    utc_now_iso(),
                ),
            )
            conn.executemany(
                "INSERT INTO cues (job_id, cue_index, chunk_idx, start_ms, end_ms,"
                " srt_number, original_text, current_text)"
                " VALUES (?, ?, -1, ?, ?, ?, ?, ?)",
                [
                    (job_id, c.cue_index, c.start_ms, c.end_ms, c.srt_number, c.text, c.text)
                    for c in parsed.cues
                ],
            )
            add_event(
                conn,
                job_id,
                "job_created",
                payload={
                    "srt_filename": srt_filename,
                    "media_filename": media_filename,
                    "window_ms": window_seconds * 1000,
                    "cue_count": len(parsed.cues),
                },
            )
    except Exception:
        _rmtree_robust(job_path)  # don't leave orphan files behind
        raise

    _dispatch_processing(job_id)
    return job_id


def _dispatch_processing(job_id: str) -> None:
    if config.sync_processing():
        process_job(job_id)
    else:
        threading.Thread(target=_process_job_thread, args=(job_id,), daemon=True).start()


def _process_job_thread(job_id: str) -> None:
    try:
        process_job(job_id)
    finally:
        db.close_thread_conn()


def process_job(job_id: str) -> None:
    """Probe media, compute chunks, extract audio; job -> ready (or error).

    Runs in a background thread (its own DB connection) unless
    VERBATIM_SYNC_PROCESSING=1. No-ops if the job vanished meanwhile.
    """
    conn = db.get_conn()
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        return
    try:
        backend = get_backend()
        media_path = Path(row["media_path"])
        duration_ms = backend.probe(media_path)

        cue_rows = conn.execute(
            "SELECT cue_index, start_ms, end_ms FROM cues WHERE job_id = ? ORDER BY cue_index",
            (job_id,),
        ).fetchall()
        spans = [(r["start_ms"], r["end_ms"]) for r in cue_rows]
        last_cue_end = max((end for _, end in spans), default=0)
        timeline_ms = max(duration_ms, last_cue_end, 1)

        warnings: list[str] = json.loads(row["warnings"] or "[]")
        if last_cue_end > duration_ms:
            warnings.append(
                f"Subtitles extend {last_cue_end - duration_ms} ms past the end of the "
                "media; playback clamps to the media end."
            )

        chunks = compute_chunks(spans, timeline_ms, row["window_ms"])
        assignment = assign_cues_to_chunks(spans, chunks)
        audio_path, audio_mime = backend.extract_audio(media_path, config.job_dir(job_id))

        with conn:
            # The job may have been deleted while we were processing.
            if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone() is None:
                return
            conn.execute("DELETE FROM chunks WHERE job_id = ?", (job_id,))
            conn.executemany(
                "INSERT INTO chunks (job_id, idx, start_ms, end_ms, finished)"
                " VALUES (?, ?, ?, ?, 0)",
                [(job_id, i, a, b) for i, (a, b) in enumerate(chunks)],
            )
            conn.executemany(
                "UPDATE cues SET chunk_idx = ? WHERE job_id = ? AND cue_index = ?",
                [
                    (chunk_idx, job_id, cue["cue_index"])
                    for cue, chunk_idx in zip(cue_rows, assignment)
                ],
            )
            conn.execute(
                "UPDATE jobs SET status = 'ready', error = NULL, duration_ms = ?,"
                " timeline_ms = ?, chunk_count = ?,"
                " last_chunk_index = MIN(last_chunk_index, ?),"
                " audio_path = ?, audio_mime = ?, warnings = ? WHERE id = ?",
                (
                    duration_ms,
                    timeline_ms,
                    len(chunks),
                    len(chunks) - 1,
                    str(audio_path),
                    audio_mime,
                    json.dumps(warnings),
                    job_id,
                ),
            )
            add_event(
                conn,
                job_id,
                "job_ready",
                payload={
                    "duration_ms": duration_ms,
                    "timeline_ms": timeline_ms,
                    "chunk_count": len(chunks),
                },
            )
    except Exception as exc:  # noqa: BLE001 — any failure becomes job error state
        message = str(exc) or exc.__class__.__name__
        try:
            with conn:
                if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone() is None:
                    return
                conn.execute(
                    "UPDATE jobs SET status = 'error', error = ? WHERE id = ?",
                    (message, job_id),
                )
                add_event(conn, job_id, "job_error", payload={"error": message, "where": "processing"})
        except Exception:
            pass  # nothing sane left to record


def reprocess_job(job_id: str) -> None:
    """Retry a failed job (status must be 'error')."""
    conn = db.get_conn()
    if conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone() is None:
        raise JobNotFound(f"no job with id {job_id}")
    with conn:
        flipped = conn.execute(
            "UPDATE jobs SET status = 'processing', error = NULL"
            " WHERE id = ? AND status = 'error'",
            (job_id,),
        )
        if flipped.rowcount == 0:
            raise JobBusy("only failed jobs can be reprocessed")
    _dispatch_processing(job_id)


# ---------------------------------------------------------------- deletion

def delete_job(job_id: str) -> None:
    """Delete a job and its files. Refused while processing (409 JobBusy)."""
    conn = db.get_conn()
    row = conn.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise JobNotFound(f"no job with id {job_id}")
    if row["status"] == "processing":
        raise JobBusy("job is still processing; wait for it to finish (or fail) before deleting")
    with conn:
        conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))  # CASCADE clears the rest
    _rmtree_robust(config.job_dir(job_id))


def _rmtree_robust(path: Path, attempts: int = 4) -> None:
    """Windows-safe rmtree: clears read-only attributes, retries transient locks."""
    if not path.exists():
        return

    def _onexc(func, p, exc):  # clear read-only and retry the failed op once
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except Exception:
            raise exc

    for attempt in range(attempts):
        try:
            shutil.rmtree(path, onexc=_onexc)
            return
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.2 * (attempt + 1))


# ---------------------------------------------------------------- queries

def _job_row_or_404(conn: sqlite3.Connection, job_id: str) -> sqlite3.Row:
    row = conn.execute(_JOB_SUMMARY_SQL + " WHERE j.id = ?", (job_id,)).fetchone()
    if row is None:
        raise JobNotFound(f"no job with id {job_id}")
    return row


_JOB_SUMMARY_SQL = """
SELECT j.*,
  (SELECT COUNT(*) FROM chunks c WHERE c.job_id = j.id AND c.finished = 1) AS finished_count,
  (SELECT COUNT(DISTINCT q.chunk_idx) FROM cues q
     WHERE q.job_id = j.id AND q.current_text <> q.original_text) AS changed_count,
  EXISTS(SELECT 1 FROM events e WHERE e.job_id = j.id AND e.type = 'export') AS exported
FROM jobs j
"""


def _summary_from_row(row: sqlite3.Row) -> models.JobSummary:
    return models.JobSummary(
        id=row["id"],
        name=row["name"],
        status=row["status"],
        error=row["error"],
        created_at=row["created_at"],
        window_ms=row["window_ms"],
        cue_count=row["cue_count"],
        chunk_count=row["chunk_count"],
        finished_count=row["finished_count"],
        changed_count=row["changed_count"],
        exported=bool(row["exported"]),
    )


def list_jobs() -> list[models.JobSummary]:
    conn = db.get_conn()
    rows = conn.execute(_JOB_SUMMARY_SQL + " ORDER BY j.created_at DESC, j.id").fetchall()
    return [_summary_from_row(r) for r in rows]


def get_job_detail(job_id: str) -> models.JobDetail:
    conn = db.get_conn()
    row = _job_row_or_404(conn, job_id)
    chunk_rows = conn.execute(
        """
        SELECT c.idx, c.start_ms, c.end_ms, c.finished,
          EXISTS(SELECT 1 FROM cues q WHERE q.job_id = c.job_id AND q.chunk_idx = c.idx
                   AND q.current_text <> q.original_text) AS changed,
          (SELECT COUNT(*) FROM cues q WHERE q.job_id = c.job_id AND q.chunk_idx = c.idx)
            AS cue_count
        FROM chunks c WHERE c.job_id = ? ORDER BY c.idx
        """,
        (job_id,),
    ).fetchall()
    summary = _summary_from_row(row)
    return models.JobDetail(
        **summary.model_dump(),
        srt_filename=row["srt_filename"],
        media_filename=row["media_filename"],
        duration_ms=row["duration_ms"],
        timeline_ms=row["timeline_ms"],
        audio_mime=row["audio_mime"],
        last_chunk_index=row["last_chunk_index"],
        warnings=json.loads(row["warnings"] or "[]"),
        chunks=[
            models.ChunkSummary(
                idx=c["idx"],
                start_ms=c["start_ms"],
                end_ms=c["end_ms"],
                finished=bool(c["finished"]),
                changed=bool(c["changed"]),
                cue_count=c["cue_count"],
            )
            for c in chunk_rows
        ],
        exports=list_exports(job_id, conn=conn),
    )


def list_exports(job_id: str, conn: sqlite3.Connection | None = None) -> list[models.ExportInfo]:
    """Export history from the event log (newest first); sizes from disk."""
    conn = conn or db.get_conn()
    rows = conn.execute(
        "SELECT ts, payload FROM events WHERE job_id = ? AND type = 'export' ORDER BY id DESC",
        (job_id,),
    ).fetchall()
    exports: list[models.ExportInfo] = []
    for r in rows:
        payload = json.loads(r["payload"] or "{}")
        filename = payload.get("filename", "")
        path = config.job_dir(job_id) / "exports" / filename
        size = path.stat().st_size if path.is_file() else 0
        exports.append(models.ExportInfo(filename=filename, exported_at=r["ts"], size=size))
    return exports
