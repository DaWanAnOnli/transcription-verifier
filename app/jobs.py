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
from .errors import (
    ChunkNotFound,
    InvalidInput,
    JobBusy,
    JobNotFound,
    NotAllFinished,
    ResourceNotFound,
)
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


# ------------------------------------------------------- chunks / editing

def _plain_job_row(conn: sqlite3.Connection, job_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise JobNotFound(f"no job with id {job_id}")
    return row


def require_job(job_id: str) -> None:
    """Raise JobNotFound unless the job exists (lightweight existence check)."""
    _plain_job_row(db.get_conn(), job_id)


def _require_ready(row: sqlite3.Row) -> None:
    if row["status"] != "ready":
        raise JobBusy(f"job is not ready (status: {row['status']})")


def _event_from_row(row: sqlite3.Row) -> models.Event:
    return models.Event(
        id=row["id"],
        type=row["type"],
        ts=row["ts"],
        chunk_idx=row["chunk_idx"],
        payload=json.loads(row["payload"]) if row["payload"] else None,
    )


def list_events(job_id: str, chunk_idx: int | None = None, limit: int = 200) -> list[models.Event]:
    """Event history, newest first."""
    conn = db.get_conn()
    _plain_job_row(conn, job_id)
    sql = "SELECT * FROM events WHERE job_id = ?"
    args: list[Any] = [job_id]
    if chunk_idx is not None:
        sql += " AND chunk_idx = ?"
        args.append(chunk_idx)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 1000)))
    return [_event_from_row(r) for r in conn.execute(sql, args).fetchall()]


_CHUNK_HISTORY_LIMIT = 100


def _chunk_detail(conn: sqlite3.Connection, job_id: str, idx: int) -> models.ChunkDetail:
    chunk = conn.execute(
        "SELECT * FROM chunks WHERE job_id = ? AND idx = ?", (job_id, idx)
    ).fetchone()
    if chunk is None:
        raise ChunkNotFound(f"job has no chunk {idx}")
    cue_rows = conn.execute(
        "SELECT * FROM cues WHERE job_id = ? AND chunk_idx = ?"
        " ORDER BY start_ms, cue_index",
        (job_id, idx),
    ).fetchall()
    (chunk_count,) = conn.execute(
        "SELECT chunk_count FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()
    history_rows = conn.execute(
        "SELECT * FROM events WHERE job_id = ? AND chunk_idx = ? ORDER BY id DESC LIMIT ?",
        (job_id, idx, _CHUNK_HISTORY_LIMIT),
    ).fetchall()
    return models.ChunkDetail(
        idx=idx,
        start_ms=chunk["start_ms"],
        end_ms=chunk["end_ms"],
        finished=bool(chunk["finished"]),
        changed=any(r["current_text"] != r["original_text"] for r in cue_rows),
        has_prev=idx > 0,
        has_next=idx < chunk_count - 1,
        cues=[
            models.CueView(
                cue_index=r["cue_index"],
                srt_number=r["srt_number"],
                start_ms=r["start_ms"],
                end_ms=r["end_ms"],
                original_text=r["original_text"],
                current_text=r["current_text"],
            )
            for r in cue_rows
        ],
        history=[_event_from_row(r) for r in history_rows],
    )


def get_chunk(job_id: str, idx: int) -> models.ChunkDetail:
    conn = db.get_conn()
    _plain_job_row(conn, job_id)
    return _chunk_detail(conn, job_id, idx)


def save_chunk(job_id: str, idx: int, cue_edits: list[models.SaveCueIn]) -> models.ChunkDetail:
    """Commit the chunk's cue texts (single transaction + one chunk_saved event).

    Every save is recorded — including no-op saves (empty ``changes``), which
    document that Save was pressed. "Changed" remains derived against the
    immutable original text.
    """
    conn = db.get_conn()
    row = _plain_job_row(conn, job_id)
    _require_ready(row)
    with conn:
        if conn.execute(
            "SELECT 1 FROM chunks WHERE job_id = ? AND idx = ?", (job_id, idx)
        ).fetchone() is None:
            raise ChunkNotFound(f"job has no chunk {idx}")
        current = {
            r["cue_index"]: r["current_text"]
            for r in conn.execute(
                "SELECT cue_index, current_text FROM cues WHERE job_id = ? AND chunk_idx = ?",
                (job_id, idx),
            )
        }
        unknown = [e.cue_index for e in cue_edits if e.cue_index not in current]
        if unknown:
            raise InvalidInput(f"cue(s) {unknown} are not part of chunk {idx}")

        changes: list[dict[str, Any]] = []
        for edit in cue_edits:
            old = current[edit.cue_index]
            if edit.text != old:
                conn.execute(
                    "UPDATE cues SET current_text = ? WHERE job_id = ? AND cue_index = ?",
                    (edit.text, job_id, edit.cue_index),
                )
                changes.append({"cue_index": edit.cue_index, "old": old, "new": edit.text})
                current[edit.cue_index] = edit.text

        (chunk_changed,) = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM cues WHERE job_id = ? AND chunk_idx = ?"
            " AND current_text <> original_text)",
            (job_id, idx),
        ).fetchone()
        add_event(
            conn,
            job_id,
            "chunk_saved",
            chunk_idx=idx,
            payload={"changes": changes, "chunk_changed": bool(chunk_changed)},
        )
    return _chunk_detail(conn, job_id, idx)


def set_finished(job_id: str, idx: int, finished: bool) -> models.FinishOut:
    """Toggle a chunk's finished flag; every toggle writes a timestamped event."""
    conn = db.get_conn()
    row = _plain_job_row(conn, job_id)
    _require_ready(row)
    with conn:
        updated = conn.execute(
            "UPDATE chunks SET finished = ? WHERE job_id = ? AND idx = ?",
            (1 if finished else 0, job_id, idx),
        )
        if updated.rowcount == 0:
            raise ChunkNotFound(f"job has no chunk {idx}")
        add_event(conn, job_id, "finish_set" if finished else "finish_unset", chunk_idx=idx)
        (remaining,) = conn.execute(
            "SELECT COUNT(*) FROM chunks WHERE job_id = ? AND finished = 0", (job_id,)
        ).fetchone()
    return models.FinishOut(finished=finished, all_finished=remaining == 0)


def set_position(job_id: str, chunk_index: int) -> None:
    """Persist the last-visited chunk for resume. Not evented (navigation state)."""
    conn = db.get_conn()
    row = _plain_job_row(conn, job_id)
    if not (0 <= chunk_index < row["chunk_count"]):
        raise InvalidInput(
            f"chunk_index must be between 0 and {max(row['chunk_count'] - 1, 0)}"
        )
    with conn:
        conn.execute(
            "UPDATE jobs SET last_chunk_index = ? WHERE id = ?", (chunk_index, job_id)
        )


# ---------------------------------------------------------------- export

def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")
    return slug[:40] or "job"


def _compose_current_srt(conn: sqlite3.Connection, job_id: str) -> tuple[str, int]:
    cue_rows = conn.execute(
        "SELECT srt_number, start_ms, end_ms, current_text FROM cues"
        " WHERE job_id = ? ORDER BY cue_index",
        (job_id,),
    ).fetchall()
    content = srt_utils.compose_cues(
        (r["srt_number"], r["start_ms"], r["end_ms"], r["current_text"]) for r in cue_rows
    )
    return content, len(cue_rows)


def export_job(job_id: str) -> models.ExportCreated:
    """Write the final SRT (original timings + current text).

    Gated: job must be ready AND every chunk finished. Each successful export
    is written to a unique file (millisecond stamp + exclusive create with a
    collision bump) and documented with a timestamped ``export`` event.
    """
    conn = db.get_conn()
    row = _plain_job_row(conn, job_id)
    _require_ready(row)
    (unfinished,) = conn.execute(
        "SELECT COUNT(*) FROM chunks WHERE job_id = ? AND finished = 0", (job_id,)
    ).fetchone()
    if row["chunk_count"] == 0 or unfinished:
        raise NotAllFinished(
            f"{unfinished} of {row['chunk_count']} chunk(s) are not finished yet"
        )

    content, cue_count = _compose_current_srt(conn, job_id)
    data = content.encode("utf-8")
    exports_dir = config.job_dir(job_id) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%S") + f".{now.microsecond // 1000:03d}Z"
    base = f"{_slugify(row['name'])}_verified_{stamp}"
    filename = f"{base}.srt"
    bump = 1
    while True:
        try:
            with open(exports_dir / filename, "xb") as fh:  # exclusive create
                fh.write(data)
            break
        except FileExistsError:
            bump += 1
            filename = f"{base}_{bump}.srt"

    with conn:
        ts = add_event(
            conn,
            job_id,
            "export",
            payload={
                "filename": filename,
                "path": f"exports/{filename}",
                "cue_count": cue_count,
            },
        )
    return models.ExportCreated(filename=filename, exported_at=ts)


def compose_working_srt(job_id: str) -> tuple[str, str]:
    """The in-progress SRT, composed fresh from the DB (derived, never stored).

    Returns ``(content, suggested_filename)``.
    """
    conn = db.get_conn()
    row = _plain_job_row(conn, job_id)
    _require_ready(row)
    content, _ = _compose_current_srt(conn, job_id)
    return content, f"{_slugify(row['name'])}_working.srt"


def get_export_file(job_id: str, filename: str) -> Path:
    """Resolve an export file path; the route layer guards traversal first."""
    conn = db.get_conn()
    _plain_job_row(conn, job_id)
    if filename != Path(filename).name or ".." in filename:
        raise InvalidInput("invalid export filename")  # defense in depth
    path = config.job_dir(job_id) / "exports" / filename
    if not path.is_file():
        raise ResourceNotFound(f"no export named {filename}")
    return path


def get_audio(job_id: str) -> tuple[Path, str]:
    """Resolve the extracted audio track for playback."""
    conn = db.get_conn()
    row = _plain_job_row(conn, job_id)
    if not row["audio_path"]:
        raise ResourceNotFound("audio is not available for this job yet")
    path = Path(row["audio_path"])
    if not path.is_file():
        raise ResourceNotFound("audio file is missing on disk")
    return path, row["audio_mime"] or "application/octet-stream"
