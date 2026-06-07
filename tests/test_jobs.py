"""Service-layer tests (FakeBackend, synchronous processing)."""
import hashlib
import io
import json

import pytest

from app import config, db, jobs, models, srt_utils
from app.errors import (
    BadSrt,
    ChunkNotFound,
    InvalidInput,
    JobBusy,
    JobNotFound,
    NotAllFinished,
    ResourceNotFound,
)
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


# ================================================================ M3: editing

def edits(*pairs):
    return [models.SaveCueIn(cue_index=i, text=t) for i, t in pairs]


def finish_all(job_id):
    detail = jobs.get_job_detail(job_id)
    out = None
    for chunk in detail.chunks:
        out = jobs.set_finished(job_id, chunk.idx, True)
    return out


def chunk_of_cue(job_id, cue_index):
    return db.get_conn().execute(
        "SELECT chunk_idx FROM cues WHERE job_id = ? AND cue_index = ?", (job_id, cue_index)
    ).fetchone()[0]


def test_get_chunk_shape_and_navigation_flags():
    job_id = create_sample_job()
    detail = jobs.get_job_detail(job_id)
    first = jobs.get_chunk(job_id, 0)
    assert first.has_prev is False
    assert first.has_next is (detail.chunk_count > 1)
    last = jobs.get_chunk(job_id, detail.chunk_count - 1)
    assert last.has_next is False
    assert first.history == []
    assert first.finished is False and first.changed is False
    # cues ordered and carrying both texts
    cue_lists = [jobs.get_chunk(job_id, c.idx).cues for c in detail.chunks]
    all_cues = [c for chunk_cues in cue_lists for c in chunk_cues]
    assert len(all_cues) == 3
    assert all(c.original_text == c.current_text for c in all_cues)


def test_get_chunk_404s():
    job_id = create_sample_job()
    with pytest.raises(ChunkNotFound):
        jobs.get_chunk(job_id, 999)
    with pytest.raises(JobNotFound):
        jobs.get_chunk("missing", 0)


def test_save_marks_changed_and_documents_diff():
    job_id = create_sample_job()
    idx = chunk_of_cue(job_id, 0)
    detail = jobs.save_chunk(job_id, idx, edits((0, "Hello there, verified.")))
    assert detail.changed is True
    assert [c.current_text for c in detail.cues if c.cue_index == 0] == ["Hello there, verified."]
    assert [c.original_text for c in detail.cues if c.cue_index == 0] == ["Hello there."]

    (event,) = get_events(job_id, "chunk_saved")
    assert event["chunk_idx"] == idx
    payload = json.loads(event["payload"])
    assert payload["chunk_changed"] is True
    assert payload["changes"] == [
        {"cue_index": 0, "old": "Hello there.", "new": "Hello there, verified."}
    ]
    assert event["ts"].endswith("Z")


def test_save_back_to_original_clears_changed():
    """THE core semantic: 'changed' compares against the ORIGINAL, not the last commit."""
    job_id = create_sample_job()
    idx = chunk_of_cue(job_id, 0)
    assert jobs.save_chunk(job_id, idx, edits((0, "edited once"))).changed is True
    assert jobs.save_chunk(job_id, idx, edits((0, "edited twice"))).changed is True
    restored = jobs.save_chunk(job_id, idx, edits((0, "Hello there.")))
    assert restored.changed is False  # identical to original -> not changed
    # ...but the full history of all three saves is documented
    saves = get_events(job_id, "chunk_saved")
    assert len(saves) == 3
    assert json.loads(saves[-1]["payload"])["chunk_changed"] is False


def test_noop_save_still_documented():
    job_id = create_sample_job()
    idx = chunk_of_cue(job_id, 0)
    detail = jobs.save_chunk(job_id, idx, edits((0, "Hello there.")))  # same text
    assert detail.changed is False
    (event,) = get_events(job_id, "chunk_saved")
    payload = json.loads(event["payload"])
    assert payload == {"changes": [], "chunk_changed": False}


def test_save_rejects_cue_not_in_chunk():
    job_id = create_sample_job(window_seconds=5)  # cues spread over several chunks
    idx0 = chunk_of_cue(job_id, 0)
    idx2 = chunk_of_cue(job_id, 2)
    assert idx0 != idx2, "fixture should spread cues across chunks"
    with pytest.raises(InvalidInput):
        jobs.save_chunk(job_id, idx0, edits((2, "wrong chunk")))
    # the failed save must not have written anything
    assert get_events(job_id, "chunk_saved") == []
    row = db.get_conn().execute(
        "SELECT current_text FROM cues WHERE job_id = ? AND cue_index = 2", (job_id,)
    ).fetchone()
    assert row["current_text"] == "Multi-line cue:\nsecond line here."


def test_save_rejected_when_not_ready():
    job_id = create_sample_job()
    conn = db.get_conn()
    with conn:
        conn.execute("UPDATE jobs SET status = 'processing' WHERE id = ?", (job_id,))
    with pytest.raises(JobBusy):
        jobs.save_chunk(job_id, 0, edits((0, "nope")))


def test_save_history_appears_in_chunk_detail():
    job_id = create_sample_job()
    idx = chunk_of_cue(job_id, 0)
    jobs.save_chunk(job_id, idx, edits((0, "first edit")))
    jobs.set_finished(job_id, idx, True)
    detail = jobs.get_chunk(job_id, idx)
    types = [e.type for e in detail.history]
    assert types == ["finish_set", "chunk_saved"]  # newest first
    assert all(e.ts.endswith("Z") for e in detail.history)


# ---------------------------------------------------------------- finish

def test_finish_toggle_events_and_all_finished():
    job_id = create_sample_job()
    detail = jobs.get_job_detail(job_id)
    out = jobs.set_finished(job_id, 0, True)
    assert out.finished is True
    assert out.all_finished is (detail.chunk_count == 1)

    out = jobs.set_finished(job_id, 0, False)
    assert out.finished is False and out.all_finished is False

    events = get_events(job_id)
    types = [e["type"] for e in events if e["type"].startswith("finish_")]
    assert types == ["finish_set", "finish_unset"]  # every toggle documented
    assert jobs.list_jobs()[0].finished_count == 0


def test_finish_unknown_chunk_raises():
    job_id = create_sample_job()
    with pytest.raises(ChunkNotFound):
        jobs.set_finished(job_id, 999, True)


# ---------------------------------------------------------------- position

def test_position_persists_and_validates():
    job_id = create_sample_job(window_seconds=5)
    count = jobs.get_job_detail(job_id).chunk_count
    assert count > 1
    jobs.set_position(job_id, count - 1)
    assert jobs.get_job_detail(job_id).last_chunk_index == count - 1
    with pytest.raises(InvalidInput):
        jobs.set_position(job_id, count)
    with pytest.raises(InvalidInput):
        jobs.set_position(job_id, -1)
    # position changes are deliberately not evented
    assert all(not e["type"].startswith("position") for e in get_events(job_id))


# ---------------------------------------------------------------- export

def test_export_gated_until_all_finished():
    job_id = create_sample_job()
    with pytest.raises(NotAllFinished):
        jobs.export_job(job_id)
    assert get_events(job_id, "export") == []

    out = finish_all(job_id)
    assert out.all_finished is True
    created = jobs.export_job(job_id)
    assert created.filename.endswith(".srt")
    assert created.exported_at.endswith("Z")
    (event,) = get_events(job_id, "export")
    assert json.loads(event["payload"])["filename"] == created.filename


def test_unfinishing_a_chunk_blocks_export_again_but_keeps_exports():
    job_id = create_sample_job()
    finish_all(job_id)
    first = jobs.export_job(job_id)
    jobs.set_finished(job_id, 0, False)
    with pytest.raises(NotAllFinished):
        jobs.export_job(job_id)
    exports = jobs.list_exports(job_id)
    assert [e.filename for e in exports] == [first.filename]
    assert (config.job_dir(job_id) / "exports" / first.filename).is_file()


def test_export_content_original_timings_current_text():
    job_id = create_sample_job()
    idx = chunk_of_cue(job_id, 1)
    jobs.save_chunk(job_id, idx, edits((1, "General Kenobi, you are a bold one!")))
    finish_all(job_id)
    created = jobs.export_job(job_id)

    exported = (config.job_dir(job_id) / "exports" / created.filename).read_bytes()
    parsed = srt_utils.parse_srt_bytes(exported)
    original = srt_utils.parse_srt_bytes(SAMPLE_SRT)
    # timings and numbering identical to the ORIGINAL
    assert [(c.srt_number, c.start_ms, c.end_ms) for c in parsed.cues] == [
        (c.srt_number, c.start_ms, c.end_ms) for c in original.cues
    ]
    # text reflects the current (edited) state
    assert parsed.cues[1].text == "General Kenobi, you are a bold one!"
    assert parsed.cues[0].text == "Hello there."


def test_double_export_two_distinct_files_retained():
    job_id = create_sample_job()
    finish_all(job_id)
    first = jobs.export_job(job_id)
    second = jobs.export_job(job_id)
    assert first.filename != second.filename
    exports_dir = config.job_dir(job_id) / "exports"
    assert (exports_dir / first.filename).is_file()
    assert (exports_dir / second.filename).is_file()
    assert len(get_events(job_id, "export")) == 2
    listed = jobs.list_exports(job_id)
    assert {e.filename for e in listed} == {first.filename, second.filename}
    assert all(e.size > 0 for e in listed)


def test_full_workflow_original_srt_byte_identity():
    """Create -> edit -> save -> finish -> export twice; original.srt must be untouched."""
    data = b"\xef\xbb\xbf" + SAMPLE_SRT
    before = hashlib.sha256(data).hexdigest()
    job_id = create_sample_job(srt_data=data)
    idx = chunk_of_cue(job_id, 0)
    jobs.save_chunk(job_id, idx, edits((0, "completely rewritten")))
    jobs.save_chunk(job_id, idx, edits((0, "rewritten again")))
    finish_all(job_id)
    jobs.export_job(job_id)
    jobs.export_job(job_id)
    jobs.compose_working_srt(job_id)
    after = hashlib.sha256((config.job_dir(job_id) / "original.srt").read_bytes()).hexdigest()
    assert after == before


# ---------------------------------------------------------------- working copy

def test_working_srt_composed_fresh_never_stored():
    job_id = create_sample_job()
    idx = chunk_of_cue(job_id, 0)
    jobs.save_chunk(job_id, idx, edits((0, "fresh from the database")))
    content, filename = jobs.compose_working_srt(job_id)
    assert "fresh from the database" in content
    assert filename.endswith("_working.srt")
    # derived, never stored: no working file anywhere in the job dir
    files = {p.name for p in config.job_dir(job_id).rglob("*") if p.is_file()}
    assert not any("working" in name for name in files)


def test_working_srt_requires_ready():
    job_id = create_sample_job()
    conn = db.get_conn()
    with conn:
        conn.execute("UPDATE jobs SET status = 'error' WHERE id = ?", (job_id,))
    with pytest.raises(JobBusy):
        jobs.compose_working_srt(job_id)


# ---------------------------------------------------------------- events api

def test_list_events_filter_and_order():
    job_id = create_sample_job()
    idx = chunk_of_cue(job_id, 0)
    jobs.save_chunk(job_id, idx, edits((0, "one")))
    jobs.set_finished(job_id, idx, True)
    all_events = jobs.list_events(job_id)
    assert [e.type for e in all_events[:2]] == ["finish_set", "chunk_saved"]  # newest first
    assert all_events[-1].type == "job_created"
    ids = [e.id for e in all_events]
    assert ids == sorted(ids, reverse=True)

    chunk_events = jobs.list_events(job_id, chunk_idx=idx)
    assert {e.type for e in chunk_events} == {"chunk_saved", "finish_set"}
    assert jobs.list_events(job_id, limit=1)[0].type == "finish_set"
    with pytest.raises(JobNotFound):
        jobs.list_events("missing")


# ---------------------------------------------------------------- audio/files

def test_get_audio_resolves_extracted_file():
    job_id = create_sample_job()
    path, mime = jobs.get_audio(job_id)
    assert path.is_file()
    assert mime == "audio/mp4"


def test_get_audio_404_when_not_processed():
    job_id = create_sample_job(media_bytes=b"FAKE:NOAUDIO")  # job errors, no audio
    with pytest.raises(ResourceNotFound):
        jobs.get_audio(job_id)


def test_get_export_file_guards():
    job_id = create_sample_job()
    finish_all(job_id)
    created = jobs.export_job(job_id)
    assert jobs.get_export_file(job_id, created.filename).is_file()
    with pytest.raises(ResourceNotFound):
        jobs.get_export_file(job_id, "nope.srt")
    with pytest.raises(InvalidInput):
        jobs.get_export_file(job_id, "..\\original.srt")
