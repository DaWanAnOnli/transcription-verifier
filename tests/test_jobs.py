"""Service-layer tests (FakeBackend, synchronous processing)."""
import hashlib
import io
import json

import pytest

from app import config, db, jobs
from app.errors import BadSrt, InvalidInput, JobBusy, JobNotFound
from tests.fixtures.gen_fixtures import SAMPLE_SRT, make_srt_bytes, make_wav_bytes


def create_sample_job(
    *,
    name="Test job",
    window_seconds=30,
    srt_data=SAMPLE_SRT,
    media_name="tone.wav",
    media_bytes=None,
):
    db.migrate()
    media = media_bytes if media_bytes is not None else make_wav_bytes(duration_s=3.0)
    return jobs.create_job(
        name=name,
        window_seconds=window_seconds,
        srt_filename="sample.srt",
        srt_data=srt_data,
        media_filename=media_name,
        media_stream=io.BytesIO(media),
    )


def get_job_row(job_id):
    return db.get_conn().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def get_events(job_id, type_=None):
    sql = "SELECT * FROM events WHERE job_id = ?"
    args = [job_id]
    if type_:
        sql += " AND type = ?"
        args.append(type_)
    return db.get_conn().execute(sql + " ORDER BY id", args).fetchall()


# ---------------------------------------------------------------- lifecycle

def test_create_processes_to_ready():
    job_id = create_sample_job()
    row = get_job_row(job_id)
    assert row["status"] == "ready"
    assert row["error"] is None
    # FakeBackend reads the real WAV duration (3s)
    assert 2_900 <= row["duration_ms"] <= 3_100
    # timeline extends to the last cue end (8250ms > 3s media)
    assert row["timeline_ms"] == 8_250
    assert row["cue_count"] == 3
    assert row["chunk_count"] >= 1
    assert row["audio_path"] and row["audio_mime"] == "audio/mp4"

    conn = db.get_conn()
    chunk_rows = conn.execute(
        "SELECT * FROM chunks WHERE job_id = ? ORDER BY idx", (job_id,)
    ).fetchall()
    assert len(chunk_rows) == row["chunk_count"]
    assert chunk_rows[0]["start_ms"] == 0
    assert chunk_rows[-1]["end_ms"] == row["timeline_ms"]

    cue_rows = conn.execute("SELECT * FROM cues WHERE job_id = ?", (job_id,)).fetchall()
    assert all(c["chunk_idx"] >= 0 for c in cue_rows)
    assert all(c["current_text"] == c["original_text"] for c in cue_rows)

    assert len(get_events(job_id, "job_created")) == 1
    assert len(get_events(job_id, "job_ready")) == 1


def test_event_timestamps_are_utc_iso():
    job_id = create_sample_job()
    for event in get_events(job_id):
        assert event["ts"].endswith("Z")
        assert "T" in event["ts"]


def test_warning_when_cues_extend_past_media():
    job_id = create_sample_job()  # 3s media, cues to 8.25s
    warnings = json.loads(get_job_row(job_id)["warnings"])
    assert any("past the end of the media" in w for w in warnings)


def test_no_warning_when_media_covers_cues():
    job_id = create_sample_job(media_bytes=make_wav_bytes(duration_s=10.0))
    warnings = json.loads(get_job_row(job_id)["warnings"])
    assert warnings == []


def test_original_srt_stored_byte_identical():
    data = b"\xef\xbb\xbf" + SAMPLE_SRT  # include a BOM to prove no re-encoding
    job_id = create_sample_job(srt_data=data)
    stored = (config.job_dir(job_id) / "original.srt").read_bytes()
    assert hashlib.sha256(stored).hexdigest() == hashlib.sha256(data).hexdigest()


def test_create_rejects_bad_srt_and_leaves_no_files():
    db.migrate()
    before = set(config.jobs_dir().glob("*")) if config.jobs_dir().exists() else set()
    with pytest.raises(BadSrt):
        create_sample_job(srt_data=b"not an srt at all")
    after = set(config.jobs_dir().glob("*")) if config.jobs_dir().exists() else set()
    assert before == after
    assert db.get_conn().execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_create_rejects_window_out_of_range():
    with pytest.raises(InvalidInput):
        create_sample_job(window_seconds=4)
    with pytest.raises(InvalidInput):
        create_sample_job(window_seconds=601)


def test_create_cleans_up_when_media_write_fails():
    db.migrate()

    class ExplodingStream(io.RawIOBase):
        def read(self, size=-1):
            raise OSError("disk full (simulated)")

    with pytest.raises(OSError):
        jobs.create_job(
            name="boom",
            window_seconds=30,
            srt_filename="sample.srt",
            srt_data=SAMPLE_SRT,
            media_filename="tone.wav",
            media_stream=ExplodingStream(),
        )
    assert db.get_conn().execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert not any(config.jobs_dir().glob("*")) or not config.jobs_dir().exists()


def test_media_without_audio_stream_errors_with_event():
    job_id = create_sample_job(media_name="clip.mp4", media_bytes=b"FAKE:NOAUDIO")
    row = get_job_row(job_id)
    assert row["status"] == "error"
    assert "no audio stream" in row["error"]
    (error_event,) = get_events(job_id, "job_error")
    payload = json.loads(error_event["payload"])
    assert "no audio stream" in payload["error"]
    assert error_event["ts"].endswith("Z")


# ---------------------------------------------------------------- delete

def test_delete_removes_rows_and_files():
    job_id = create_sample_job()
    job_path = config.job_dir(job_id)
    assert job_path.exists()
    jobs.delete_job(job_id)
    assert not job_path.exists()
    conn = db.get_conn()
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM cues").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_delete_unknown_job_raises():
    db.migrate()
    with pytest.raises(JobNotFound):
        jobs.delete_job("missing")


def test_delete_blocked_while_processing():
    job_id = create_sample_job()
    conn = db.get_conn()
    with conn:  # simulate an in-flight background thread
        conn.execute("UPDATE jobs SET status = 'processing' WHERE id = ?", (job_id,))
    with pytest.raises(JobBusy):
        jobs.delete_job(job_id)
    assert config.job_dir(job_id).exists()


def test_process_job_noops_when_job_deleted():
    job_id = create_sample_job()
    conn = db.get_conn()
    with conn:
        conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    jobs.process_job(job_id)  # must not raise, must not resurrect rows
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] == 0


# ---------------------------------------------------------------- reprocess

def test_reprocess_recovers_after_error():
    job_id = create_sample_job()
    conn = db.get_conn()
    with conn:  # force an error state, as if processing had failed
        conn.execute(
            "UPDATE jobs SET status = 'error', error = 'simulated' WHERE id = ?", (job_id,)
        )
    jobs.reprocess_job(job_id)
    row = get_job_row(job_id)
    assert row["status"] == "ready"
    assert row["error"] is None
    # two successful processing passes -> two job_ready events
    assert len(get_events(job_id, "job_ready")) == 2


def test_reprocess_requires_error_state():
    job_id = create_sample_job()  # ready
    with pytest.raises(JobBusy):
        jobs.reprocess_job(job_id)
    with pytest.raises(JobNotFound):
        jobs.reprocess_job("missing")


def test_reprocess_failure_stays_error():
    job_id = create_sample_job(media_name="clip.mp4", media_bytes=b"FAKE:NOAUDIO")
    assert get_job_row(job_id)["status"] == "error"
    jobs.reprocess_job(job_id)  # still no audio stream -> errors again
    row = get_job_row(job_id)
    assert row["status"] == "error"
    assert len(get_events(job_id, "job_error")) == 2


# ---------------------------------------------------------------- queries

def test_list_jobs_counts_and_order():
    first = create_sample_job(name="first")
    second = create_sample_job(name="second")
    summaries = jobs.list_jobs()
    assert [s.id for s in summaries][:2] in ([second, first], [first, second])
    by_id = {s.id: s for s in summaries}
    assert by_id[first].cue_count == 3
    assert by_id[first].finished_count == 0
    assert by_id[first].changed_count == 0
    assert by_id[first].exported is False
    assert by_id[first].status == "ready"


def test_get_job_detail_shape():
    job_id = create_sample_job()
    detail = jobs.get_job_detail(job_id)
    assert detail.id == job_id
    assert detail.last_chunk_index == 0
    assert detail.warnings  # cue-past-media warning
    assert detail.exports == []
    assert len(detail.chunks) == detail.chunk_count
    assert detail.chunks[0].start_ms == 0
    assert detail.chunks[-1].end_ms == detail.timeline_ms
    assert sum(c.cue_count for c in detail.chunks) == detail.cue_count
    assert all(not c.finished and not c.changed for c in detail.chunks)


def test_get_job_detail_unknown_raises():
    db.migrate()
    with pytest.raises(JobNotFound):
        jobs.get_job_detail("missing")
